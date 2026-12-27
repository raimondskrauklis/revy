# backend/scripts/edge_case_judge_staging_metrics.py
"""Staging metrics for edge-case-judge (P3 calibration).

Reads staging via PRODUCTION_DATABASE_URL. TLS verification uses the system CA
store by default; for managed Postgres with a private CA, point
``sslrootcert`` at the provider CA bundle rather than disabling verification.
Sources: pipeline judge manifests, github_finding_judge_outcomes,
github_findings, github_review_runs — no new tables.

Window: pass ``--since <ISO UTC>`` (e.g. the P2 deploy timestamp for the
replay). Without ``--since`` the default window is the last 14 days.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from app.services.github_finding_judge import JUDGE_MAX_PER_RUN
from scripts.staging_metrics_common import (
    database_name,
    parse_since,
    ssl_context,
    staging_database_url,
)

DEFAULT_WINDOW_DAYS = 14

_FINDINGS_FLAG_SQL = """
SELECT count(*)::int AS findings,
       count(*) FILTER (WHERE f.potential_edge_case)::int AS flagged_findings,
       count(*) FILTER (WHERE f.potential_edge_case AND f.group_id IS NOT NULL)::int AS flagged_grouped
FROM github_findings f
JOIN github_review_runs rr ON rr.id = f.review_run_id
WHERE rr.status = 'completed'
  AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz);
"""

_FLAGGED_ROUTING_SQL = """
SELECT count(*)::int AS flagged_findings,
       count(*) FILTER (
         WHERE EXISTS (
           SELECT 1
           FROM github_pipeline_artifacts a
           JOIN github_pipeline_steps s ON s.id = a.step_id
           JOIN github_pipeline_runs pr ON pr.id = s.pipeline_run_id
           CROSS JOIN LATERAL jsonb_array_elements(a.content_json->'candidates') AS c
           WHERE pr.review_run_id = f.review_run_id
             AND s.step_type = 'judge'
             AND a.kind = 'manifest'
             AND c->>'group_id' = f.group_id::text
         )
       )::int AS flagged_routed
FROM github_findings f
JOIN github_review_runs rr ON rr.id = f.review_run_id
WHERE rr.status = 'completed'
  AND f.potential_edge_case
  AND f.group_id IS NOT NULL
  AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz);
"""

_MANIFEST_CANDIDATES_SQL = """
WITH manifests AS (
  SELECT pr.review_run_id,
         rr.created_at,
         jsonb_array_elements(a.content_json->'candidates') AS c
  FROM github_pipeline_artifacts a
  JOIN github_pipeline_steps s ON s.id = a.step_id
  JOIN github_pipeline_runs pr ON pr.id = s.pipeline_run_id
  JOIN github_review_runs rr ON rr.id = pr.review_run_id
  WHERE s.step_type = 'judge'
    AND a.kind = 'manifest'
    AND rr.status = 'completed'
    AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz)
)
SELECT count(*)::int AS total_candidates,
       count(*) FILTER (
         WHERE coalesce((c->>'potential_edge_case')::boolean, false)
       )::int AS flagged_candidates,
       count(*) FILTER (WHERE c->>'outcome' IS NOT NULL)::int AS with_outcome,
       count(*) FILTER (WHERE c->>'outcome' IS NULL)::int AS missing_outcome,
       count(*) FILTER (WHERE c->>'outcome' = 'upheld')::int AS upheld,
       count(*) FILTER (WHERE c->>'outcome' = 'dismissed')::int AS dismissed,
       count(*) FILTER (WHERE c->>'outcome' = 'modified')::int AS modified,
       percentile_cont(0.5) WITHIN GROUP (
         ORDER BY length(coalesce(c->>'user_prompt', ''))
       )::int AS user_prompt_p50,
       percentile_cont(0.5) WITHIN GROUP (
         ORDER BY coalesce((c->>'file_patch_chars')::int, 0)
       )::int AS file_patch_chars_p50,
       percentile_cont(0.5) WITHIN GROUP (
         ORDER BY coalesce((c->>'retrieval_context_chars')::int, 0)
       )::int AS retrieval_context_chars_p50
FROM manifests;
"""

_OUTCOME_MIX_SQL = """
SELECT count(*) FILTER (
         WHERE coalesce(f.potential_edge_case, false)
       )::int AS flagged_outcomes,
       count(*) FILTER (
         WHERE NOT coalesce(f.potential_edge_case, false)
       )::int AS unflagged_outcomes,
       count(*) FILTER (
         WHERE coalesce(f.potential_edge_case, false) AND o.outcome = 'upheld'
       )::int AS flagged_upheld,
       count(*) FILTER (
         WHERE coalesce(f.potential_edge_case, false) AND o.outcome = 'dismissed'
       )::int AS flagged_dismissed,
       count(*) FILTER (
         WHERE coalesce(f.potential_edge_case, false) AND o.outcome = 'modified'
       )::int AS flagged_modified,
       count(*) FILTER (
         WHERE NOT coalesce(f.potential_edge_case, false) AND o.outcome = 'upheld'
       )::int AS unflagged_upheld,
       count(*) FILTER (
         WHERE NOT coalesce(f.potential_edge_case, false) AND o.outcome = 'dismissed'
       )::int AS unflagged_dismissed,
       count(*) FILTER (
         WHERE NOT coalesce(f.potential_edge_case, false) AND o.outcome = 'modified'
       )::int AS unflagged_modified,
       count(*) FILTER (
         WHERE o.outcome = 'dismissed'
           AND coalesce(o.judge_notes, '') ~* '(not shown|not included|excerpt)'
       )::int AS dismissal_notes_missing_excerpt
FROM github_finding_judge_outcomes o
JOIN github_review_runs rr ON rr.id = o.review_run_id
LEFT JOIN LATERAL (
  SELECT bool_or(coalesce(f.potential_edge_case, false)) AS potential_edge_case
  FROM github_findings f
  WHERE f.group_id = o.group_id
    AND f.review_run_id = o.review_run_id
  HAVING count(*) > 0
) f ON true
WHERE rr.status = 'completed'
  AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz);
"""

_JUDGE_STEP_SQL = """
SELECT count(*)::int AS judge_steps,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.duration_ms)::int AS duration_ms_p50,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY s.duration_ms)::int AS duration_ms_p95,
       coalesce(sum(s.input_tokens), 0)::bigint AS input_tokens_sum,
       coalesce(sum(s.output_tokens), 0)::bigint AS output_tokens_sum,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY s.input_tokens)
         FILTER (WHERE s.input_tokens IS NOT NULL)::int AS input_tokens_p50
FROM github_pipeline_steps s
JOIN github_pipeline_runs pr ON pr.id = s.pipeline_run_id
JOIN github_review_runs rr ON rr.id = pr.review_run_id
WHERE s.step_type = 'judge'
  AND rr.status = 'completed'
  AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz);
"""

_LOAD_AND_AVAILABILITY_SQL = """
SELECT count(*)::int AS candidate_runs,
       count(*) FILTER (
         WHERE rr.judge_escalation_candidate_count > $2::int
       )::int AS overflow_runs,
       count(*) FILTER (
         WHERE rr.judge_status = 'skipped_unavailable'
       )::int AS skipped_unavailable_runs,
       coalesce(
         sum(rr.judge_escalation_candidate_count) FILTER (
           WHERE rr.judge_status = 'skipped_unavailable'
         ),
         0
       )::int AS skipped_unavailable_candidates
FROM github_review_runs rr
WHERE rr.status = 'completed'
  AND rr.judge_escalation_candidate_count > 0
  AND ($1::timestamptz IS NULL OR rr.created_at >= $1::timestamptz);
"""


@dataclass(frozen=True, slots=True)
class StagingMetricsWindow:
    since: datetime | None
    window_days: int


def _default_since(*, now: datetime | None = None, days: int = DEFAULT_WINDOW_DAYS) -> datetime:
    reference = now if now is not None else datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    return reference.astimezone(UTC) - timedelta(days=days)


def _resolve_since(since_value: str | None, *, now: datetime | None = None) -> datetime:
    if since_value:
        parsed = parse_since(since_value)
        if parsed is None:
            raise ValueError(f"invalid --since value: {since_value!r}")
        return parsed
    return _default_since(now=now)


def _window_days(since: datetime, *, now: datetime | None = None) -> int:
    reference = now if now is not None else datetime.now(UTC)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=UTC)
    delta = reference.astimezone(UTC) - since
    return max(0, round(delta.total_seconds() / 86400))


def _routing_coverage_pct(flagged_routing: dict[str, Any]) -> float | None:
    flagged = int(flagged_routing.get("flagged_findings") or 0)
    if flagged == 0:
        return None
    routed = int(flagged_routing.get("flagged_routed") or 0)
    return round(100.0 * routed / flagged, 1)


def _summarize_metrics(
    *,
    since: datetime,
    window_days: int,
    findings_flag: dict[str, Any],
    flagged_routing: dict[str, Any],
    manifest_candidates: dict[str, Any],
    outcome_mix: dict[str, Any],
    judge_step: dict[str, Any],
    load_availability: dict[str, Any],
) -> dict[str, Any]:
    return {
        "database": database_name(),
        "window": {
            "since": since.isoformat(),
            "days": window_days,
        },
        "findings_flag": findings_flag,
        "routing": {
            **flagged_routing,
            "coverage_pct": _routing_coverage_pct(flagged_routing),
        },
        "manifest_candidates": manifest_candidates,
        "outcome_mix": outcome_mix,
        "judge_step": judge_step,
        "load": load_availability,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Edge-case judge staging metrics")
    parser.add_argument(
        "--since",
        help=(
            "ISO UTC timestamp — only runs created at or after "
            f"(default: last {DEFAULT_WINDOW_DAYS} days)"
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print machine-readable JSON only",
    )
    return parser.parse_args(argv)


async def _fetch_metrics(since: datetime, *, now: datetime | None = None) -> dict[str, Any]:
    conn = await asyncpg.connect(staging_database_url(), ssl=ssl_context())
    try:
        findings_flag = dict(await conn.fetchrow(_FINDINGS_FLAG_SQL, since) or {})
        flagged_routing = dict(await conn.fetchrow(_FLAGGED_ROUTING_SQL, since) or {})
        manifest_candidates = dict(await conn.fetchrow(_MANIFEST_CANDIDATES_SQL, since) or {})
        outcome_mix = dict(await conn.fetchrow(_OUTCOME_MIX_SQL, since) or {})
        judge_step = dict(await conn.fetchrow(_JUDGE_STEP_SQL, since) or {})
        load_availability = dict(
            await conn.fetchrow(_LOAD_AND_AVAILABILITY_SQL, since, JUDGE_MAX_PER_RUN) or {}
        )
    finally:
        await conn.close()

    return _summarize_metrics(
        since=since,
        window_days=_window_days(since, now=now),
        findings_flag=findings_flag,
        flagged_routing=flagged_routing,
        manifest_candidates=manifest_candidates,
        outcome_mix=outcome_mix,
        judge_step=judge_step,
        load_availability=load_availability,
    )


def _print_metrics(metrics: dict[str, Any]) -> None:
    window = metrics["window"]
    print("Edge-case judge — staging metrics")
    print(f"  database: {metrics['database']}")
    print(f"  since: {window['since']} (span {window['days']}d)")
    print()

    findings = metrics.get("findings_flag") or {}
    print("Findings flag:")
    print(f"  findings: {findings.get('findings', 0)}")
    print(f"  flagged_findings: {findings.get('flagged_findings', 0)}")
    print(f"  flagged_grouped: {findings.get('flagged_grouped', 0)}")
    print()

    routing = metrics.get("routing") or {}
    print("Routing coverage (flagged findings -> manifest candidate):")
    print(f"  flagged_findings: {routing.get('flagged_findings', 0)}")
    print(f"  flagged_routed: {routing.get('flagged_routed', 0)}")
    print(f"  coverage_pct: {routing.get('coverage_pct')}")
    print()

    manifest = metrics.get("manifest_candidates") or {}
    print("Manifest candidates:")
    print(f"  total_candidates: {manifest.get('total_candidates', 0)}")
    print(f"  flagged_candidates: {manifest.get('flagged_candidates', 0)}")
    print(f"  with_outcome: {manifest.get('with_outcome', 0)}")
    print(f"  missing_outcome: {manifest.get('missing_outcome', 0)}")
    print(
        "  outcomes upheld/dismissed/modified: "
        f"{manifest.get('upheld', 0)}/{manifest.get('dismissed', 0)}/"
        f"{manifest.get('modified', 0)}"
    )
    print(f"  user_prompt p50 chars: {manifest.get('user_prompt_p50')}")
    print(f"  file_patch_chars p50: {manifest.get('file_patch_chars_p50')}")
    print(
        "  retrieval_context_chars p50: "
        f"{manifest.get('retrieval_context_chars_p50')}"
    )
    print()

    mix = metrics.get("outcome_mix") or {}
    print("Outcome mix (flagged vs unflagged):")
    print(
        "  flagged upheld/dismissed/modified: "
        f"{mix.get('flagged_upheld', 0)}/{mix.get('flagged_dismissed', 0)}/"
        f"{mix.get('flagged_modified', 0)}"
    )
    print(
        "  unflagged upheld/dismissed/modified: "
        f"{mix.get('unflagged_upheld', 0)}/{mix.get('unflagged_dismissed', 0)}/"
        f"{mix.get('unflagged_modified', 0)}"
    )
    print(
        "  dismissal_notes_missing_excerpt: "
        f"{mix.get('dismissal_notes_missing_excerpt', 0)}"
    )
    print()

    step = metrics.get("judge_step") or {}
    print("Judge step latency / tokens:")
    print(f"  judge_steps: {step.get('judge_steps', 0)}")
    print(
        "  duration_ms p50/p95: "
        f"{step.get('duration_ms_p50')}/{step.get('duration_ms_p95')}"
    )
    print(f"  input_tokens_sum: {step.get('input_tokens_sum', 0)}")
    print(f"  output_tokens_sum: {step.get('output_tokens_sum', 0)}")
    print(f"  input_tokens_p50: {step.get('input_tokens_p50')}")
    print()

    load = metrics.get("load") or {}
    print("Load / availability:")
    print(f"  candidate_runs: {load.get('candidate_runs', 0)}")
    print(f"  overflow_runs (>{JUDGE_MAX_PER_RUN} candidates): {load.get('overflow_runs', 0)}")
    print(
        "  skipped_unavailable runs/candidates: "
        f"{load.get('skipped_unavailable_runs', 0)}/"
        f"{load.get('skipped_unavailable_candidates', 0)}"
    )


async def _run(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    since = _resolve_since(args.since)
    metrics = await _fetch_metrics(since)
    if args.json:
        print(json.dumps(metrics, indent=2, default=str))
        return 0
    _print_metrics(metrics)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_run()))
