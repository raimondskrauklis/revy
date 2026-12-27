# backend/tests/unit/test_edge_case_judge_staging_metrics.py
"""Edge-case judge P3 — staging metrics script unit tests."""
from datetime import UTC, datetime

from scripts.edge_case_judge_staging_metrics import (
    _FLAGGED_ROUTING_SQL,
    _MANIFEST_CANDIDATES_SQL,
    _OUTCOME_MIX_SQL,
    DEFAULT_WINDOW_DAYS,
    _resolve_since,
    _routing_coverage_pct,
    _summarize_metrics,
    _window_days,
)


def test_resolve_since_uses_default_window():
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    since = _resolve_since(None, now=now)
    assert since == datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    assert DEFAULT_WINDOW_DAYS == 14


def test_resolve_since_parses_iso_with_and_without_tz():
    assert _resolve_since("2026-12-01") == datetime(2026, 12, 1, tzinfo=UTC)
    assert _resolve_since("2026-12-01T10:00:00Z") == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def test_resolve_since_rejects_invalid_value():
    import pytest

    with pytest.raises(ValueError):
        _resolve_since("not-a-date")


def test_window_days_reflects_actual_span():
    now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    assert _window_days(datetime(2026, 12, 20, 12, 0, tzinfo=UTC), now=now) == 7
    assert _window_days(now, now=now) == 0


def test_routing_coverage_pct_handles_zero_and_partial():
    assert _routing_coverage_pct({"flagged_findings": 0, "flagged_routed": 0}) is None
    assert (
        _routing_coverage_pct({"flagged_findings": 4, "flagged_routed": 3}) == 75.0
    )
    assert (
        _routing_coverage_pct({"flagged_findings": 4, "flagged_routed": 4}) == 100.0
    )


def test_summarize_metrics_merges_routing_and_window():
    metrics = _summarize_metrics(
        since=datetime(2026, 12, 1, tzinfo=UTC),
        window_days=14,
        findings_flag={"findings": 10, "flagged_findings": 4, "flagged_grouped": 4},
        flagged_routing={"flagged_findings": 4, "flagged_routed": 3},
        manifest_candidates={"total_candidates": 6, "flagged_candidates": 3},
        outcome_mix={"flagged_upheld": 1, "flagged_dismissed": 1},
        judge_step={"judge_steps": 2},
        load_availability={"candidate_runs": 2},
    )
    assert metrics["routing"]["coverage_pct"] == 75.0
    assert metrics["window"]["days"] == 14
    assert metrics["manifest_candidates"]["flagged_candidates"] == 3
    assert metrics["outcome_mix"]["flagged_upheld"] == 1
    assert metrics["judge_step"]["judge_steps"] == 2
    assert metrics["load"]["candidate_runs"] == 2


def test_metrics_sql_references_expected_sources():
    assert "github_pipeline_artifacts" in _MANIFEST_CANDIDATES_SQL
    assert "potential_edge_case" in _OUTCOME_MIX_SQL
    assert "github_pipeline_runs" in _FLAGGED_ROUTING_SQL
    assert "file_patch_chars" in _MANIFEST_CANDIDATES_SQL
    assert "user_prompt' LIKE" not in _MANIFEST_CANDIDATES_SQL
    assert "(c->>'potential_edge_case')::boolean" in _MANIFEST_CANDIDATES_SQL


def test_outcome_mix_aggregates_finding_flag_per_group_once():
    assert "LEFT JOIN LATERAL" in _OUTCOME_MIX_SQL
    assert "bool_or(coalesce(f.potential_edge_case, false))" in _OUTCOME_MIX_SQL


def test_metrics_reuses_production_judge_cap():
    from app.services.github_finding_judge import JUDGE_MAX_PER_RUN as prod_cap
    from scripts.edge_case_judge_staging_metrics import JUDGE_MAX_PER_RUN as script_cap

    assert script_cap == prod_cap
