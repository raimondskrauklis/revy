# backend/tests/unit/test_github_pr_resolution_rollup.py
"""Unit tests for PR resolution rollup manifest — PSR P0."""
from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from app.constants.enums import (
    FindingCategory,
    FindingSeverity,
    GitHubFindingGroupState,
    ResolutionMethod,
    ResolutionStatus,
)
from app.models.github_finding_group import GitHubFindingGroupORM
from app.services.github_pr_resolution_rollup import (
    PR_RESOLUTION_ROLLUP_SCHEMA_VERSION,
    build_pr_resolution_rollup,
    build_resolved_by_method,
    compute_filter_snapshot,
    count_completed_publish_jobs,
    review_count_for_in_flight_publish,
)
from app.services.github_publish_formatter import (
    PublishFormatContext,
    apply_publish_summary_thread_collapse,
    display_still_open_prior_count,
    verdict_groups,
)


def _group(**kwargs) -> GitHubFindingGroupORM:
    defaults = {
        "id": uuid.uuid4(),
        "workspace_id": uuid.uuid4(),
        "pull_request_id": uuid.uuid4(),
        "fingerprint": f"fp-{uuid.uuid4().hex[:8]}",
        "state": GitHubFindingGroupState.active,
        "severity": FindingSeverity.warning,
        "category": FindingCategory.bug,
        "title": "Issue",
        "message": "Details",
        "file_path": "app/main.py",
        "last_seen_revision_id": uuid.uuid4(),
        "resolution_status": ResolutionStatus.still_open,
    }
    defaults.update(kwargs)
    return GitHubFindingGroupORM(**defaults)


def _ctx(
    groups: list[GitHubFindingGroupORM],
    *,
    pr_active_groups: list[GitHubFindingGroupORM] | None = None,
    revision_number: int = 1,
) -> PublishFormatContext:
    return PublishFormatContext(
        pull_request_id=uuid.uuid4(),
        pull_request_number=42,
        head_sha="abc123",
        revision_number=revision_number,
        groups=groups,
        pr_active_groups=pr_active_groups,
        resolution_metrics_manifest={"transition_count": 2},
    )


def test_lifetime_reconciles_generation_only_and_hidden_active_findings():
    generation = _group(severity=FindingSeverity.info)
    pending = _group(resolution_status=ResolutionStatus.addressed)
    removed = _group(state=GitHubFindingGroupState.resolved, resolution_method=ResolutionMethod.path_removed)
    ctx = _ctx([generation], pr_active_groups=[])
    rollup = build_pr_resolution_rollup(
        ctx,
        [generation, pending, removed],
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[generation, pending],
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints=set(),
    )
    assert rollup["raised_count"] == rollup["resolved_count"] + rollup["still_open_total"] == 3
    assert rollup["still_open_total"] == rollup["still_open_display"] + rollup["filter_snapshot"]["addressed_pending_hidden"] == 2
    assert verdict_groups(ctx) == [generation]


def test_build_pr_resolution_rollup_revision_one():
    generation = _group(fingerprint="gen-1")
    ctx = _ctx([generation], pr_active_groups=[generation])
    rollup = build_pr_resolution_rollup(
        ctx,
        [generation],
        review_count=1,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[generation],
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints=set(),
    )
    assert rollup["schema_version"] == PR_RESOLUTION_ROLLUP_SCHEMA_VERSION
    assert rollup["raised_count"] == 1
    assert rollup["resolved_count"] == 0
    assert rollup["still_open_display"] == 1
    assert rollup["still_open_generation"] == 1
    assert rollup["still_open_prior"] == 0
    assert rollup["lifetime_resolution_rate_pct"] == 0.0
    assert rollup["lifetime_disclosure"] is None


def test_build_pr_resolution_rollup_legacy_pr_disclosure():
    prior = _group(fingerprint="legacy-prior")
    generation = _group(fingerprint="gen-new")
    ctx = _ctx([generation], pr_active_groups=[prior, generation], revision_number=3)
    rollup = build_pr_resolution_rollup(
        ctx,
        [prior, generation],
        review_count=1,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[prior, generation],
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints=set(),
    )
    assert rollup["raised_count"] == 2
    assert rollup["lifetime_disclosure"] is not None


def test_still_open_display_matches_block_two_row_count():
    prior = _group(fingerprint="prior-1")
    generation = _group(fingerprint="gen-1")
    filtered = [prior, generation]
    ctx = _ctx([generation], pr_active_groups=filtered)
    rollup = build_pr_resolution_rollup(
        ctx,
        filtered,
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=filtered,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints=set(),
    )
    from app.services.github_publish_formatter import _active_groups

    assert rollup["still_open_display"] == len(_active_groups(verdict_groups(ctx)))


def test_still_open_prior_matches_display_still_open_prior_count():
    prior = _group(fingerprint="prior-only")
    generation = _group(fingerprint="gen-1")
    filtered = [prior, generation]
    ctx = _ctx([generation], pr_active_groups=filtered)
    rollup = build_pr_resolution_rollup(
        ctx,
        filtered,
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=filtered,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints=set(),
    )
    assert rollup["still_open_prior"] == display_still_open_prior_count(ctx)


def test_lifetime_resolution_rate_hand_count():
    resolved = _group(
        fingerprint="resolved-1",
        state=GitHubFindingGroupState.resolved,
        resolution_method=ResolutionMethod.judge_dismissed,
        resolved_at_revision_id=uuid.uuid4(),
        last_seen_revision_id=uuid.uuid4(),
    )
    active = _group(fingerprint="active-1")
    ctx = _ctx([], pr_active_groups=[active])
    rollup = build_pr_resolution_rollup(
        ctx,
        [resolved, active],
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[active],
        publishable_fingerprints=set(),
        collapsed_fingerprints=set(),
    )
    assert rollup["resolved_count"] == 1
    assert rollup["still_open_display"] == 1
    assert rollup["lifetime_resolution_rate_pct"] == 50.0


def test_build_resolved_by_method_path_removed_bucket():
    current_revision_id = uuid.uuid4()
    prior_revision_id = uuid.uuid4()
    aged_revision_id = uuid.uuid4()
    path_removed = _group(
        fingerprint="path-removed",
        state=GitHubFindingGroupState.resolved,
        resolution_method=ResolutionMethod.path_removed,
        resolved_at_revision_id=current_revision_id,
        last_seen_revision_id=aged_revision_id,
    )
    normal = _group(
        fingerprint="normal",
        state=GitHubFindingGroupState.resolved,
        resolution_method=ResolutionMethod.absent_and_addressed,
        resolved_at_revision_id=current_revision_id,
        last_seen_revision_id=prior_revision_id,
    )
    counts = build_resolved_by_method([path_removed, normal])
    assert counts["path_removed"] == 1
    assert counts["absent_and_addressed"] == 1


def test_build_resolved_by_method_skips_path_removed_on_first_revision():
    first_revision_id = uuid.uuid4()
    group = _group(
        fingerprint="rev1",
        state=GitHubFindingGroupState.resolved,
        resolution_method=ResolutionMethod.absent_and_addressed,
        resolved_at_revision_id=first_revision_id,
        last_seen_revision_id=uuid.uuid4(),
    )
    counts = build_resolved_by_method([group])
    assert counts["path_removed"] == 0
    assert counts["absent_and_addressed"] == 1


def test_compute_filter_snapshot_collapsed_hidden():
    collapsed = _group(fingerprint="collapsed-fp")
    generation = _group(fingerprint="gen-1")
    addressed = _group(resolution_status=ResolutionStatus.addressed)
    resolved = _group(state=GitHubFindingGroupState.resolved)
    raw = [collapsed, generation, addressed, resolved]
    filtered = [generation]
    snapshot = compute_filter_snapshot(
        raw,
        filtered,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints={str(collapsed.id)},
        generation_fingerprints={str(generation.id)},
        ever_inlined_fingerprints={str(collapsed.id)},
    )
    assert snapshot == {
        "raw_active_before_filters": 2,
        "collapsed_hidden": 1,
        "orphan_never_inlined_hidden": 0,
        "compare_failed_hidden": 0,
        "addressed_pending_hidden": 1,
        "other_hidden": 0,
    }


def test_post_collapse_rollup_matches_filtered_ctx():
    prior = _group(fingerprint="prior-collapsed")
    generation = _group(fingerprint="gen-1")
    raw_pr_active = [prior, generation]
    ctx = _ctx(
        [generation],
        pr_active_groups=raw_pr_active,
        revision_number=2,
    )
    check = "check"
    issue = "issue body"
    apply_publish_summary_thread_collapse(
        check,
        issue,
        ctx,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints={str(prior.id)},
    )
    filtered = [generation]
    filtered_ctx = PublishFormatContext(
        pull_request_id=ctx.pull_request_id,
        pull_request_number=ctx.pull_request_number,
        head_sha=ctx.head_sha,
        revision_number=ctx.revision_number,
        groups=ctx.groups,
        pr_active_groups=filtered,
        resolution_metrics_manifest=ctx.resolution_metrics_manifest,
    )
    revision_id = uuid.uuid4()
    expected = build_pr_resolution_rollup(
        filtered_ctx,
        raw_pr_active,
        review_count=2,
        computed_at_revision_id=revision_id,
        raw_pr_active_groups=raw_pr_active,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints={str(prior.id)},
    )
    actual = build_pr_resolution_rollup(
        filtered_ctx,
        raw_pr_active,
        review_count=2,
        computed_at_revision_id=revision_id,
        raw_pr_active_groups=raw_pr_active,
        publishable_fingerprints={str(generation.id)},
        collapsed_fingerprints={str(prior.id)},
    )
    assert actual["still_open_display"] == expected["still_open_display"] == 1
    assert actual["filter_snapshot"]["collapsed_hidden"] == 1


@pytest.mark.asyncio
async def test_count_completed_publish_jobs():
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=3)
    count = await count_completed_publish_jobs(session, pull_request_id=uuid.uuid4())
    assert count == 3


@pytest.mark.asyncio
async def test_review_count_for_in_flight_publish_includes_current():
    session = AsyncMock()
    session.scalar = AsyncMock(return_value=2)
    count = await review_count_for_in_flight_publish(session, pull_request_id=uuid.uuid4())
    assert count == 3


# ── P3 tests: lifetime rollup ───────────────────────────────────────────────


def test_p3_raised_does_not_shrink_on_rewrite():
    """P3.1: Two revisions, second retitles leftover claims via continuation.
    raised_count stays the unique claims; resolved_count only H2/dismiss.
    No supersede rows are created after P0.
    """
    # First revision: two claims raised (security + bug)
    claim_1 = _group(
        id=uuid.uuid4(),
        fingerprint="claim-1-fp",
        state=GitHubFindingGroupState.active,
        severity=FindingSeverity.critical,
        category=FindingCategory.security,
        title="CRITICAL eval",
        file_path="app/eval.py",
    )
    claim_2 = _group(
        id=uuid.uuid4(),
        fingerprint="claim-2-fp",
        state=GitHubFindingGroupState.active,
        severity=FindingSeverity.error,
        category=FindingCategory.bug,
        title="PAT issue",
        file_path="app/page.tsx",
    )

    # Second revision: claim_1 retitled via continuation (same group.id)
    # claim_2 fixed (H2-closed)
    claim_1_retitled = _group(
        id=claim_1.id,
        fingerprint=claim_1.fingerprint,
        state=GitHubFindingGroupState.active,
        severity=FindingSeverity.critical,
        category=FindingCategory.security,
        title="INFO eval",
        file_path="app/eval.py",
    )
    claim_2_resolved = _group(
        id=claim_2.id,
        fingerprint=claim_2.fingerprint,
        state=GitHubFindingGroupState.resolved,
        severity=FindingSeverity.error,
        category=FindingCategory.bug,
        title="PAT issue",
        file_path="app/page.tsx",
        resolution_method=ResolutionMethod.absent_and_addressed,
        resolved_at_revision_id=uuid.uuid4(),
    )

    all_pr_groups = [claim_1_retitled, claim_2_resolved]
    ctx = _ctx([claim_1_retitled], pr_active_groups=[claim_1_retitled], revision_number=2)
    rollup = build_pr_resolution_rollup(
        ctx,
        all_pr_groups,
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[claim_1_retitled],
        publishable_fingerprints={str(claim_1_retitled.id)},
        collapsed_fingerprints=set(),
    )

    assert rollup["raised_count"] == 2
    assert rollup["resolved_count"] == 1
    assert rollup["still_open_display"] == 1
    assert rollup["resolved_by_method"]["absent_and_addressed"] == 1


def test_p3_h2_resolved_psr_q15_identity():
    """P3.2: N unique claims, K H2-closed, leftovers active.
    Assert raised == resolved + still_open_display + hidden_total (PSR-Q15).
    """
    rev_id = uuid.uuid4()
    claim_a = _group(
        id=uuid.uuid4(),
        fingerprint="fp-a",
        state=GitHubFindingGroupState.resolved,
        severity=FindingSeverity.error,
        category=FindingCategory.bug,
        title="Fixed A",
        file_path="app/a.py",
        resolution_method=ResolutionMethod.absent_and_addressed,
        resolved_at_revision_id=rev_id,
    )
    claim_b = _group(
        id=uuid.uuid4(),
        fingerprint="fp-b",
        state=GitHubFindingGroupState.resolved,
        severity=FindingSeverity.error,
        category=FindingCategory.bug,
        title="Fixed B",
        file_path="app/b.py",
        resolution_method=ResolutionMethod.judge_dismissed,
        resolved_at_revision_id=rev_id,
    )
    leftover_c = _group(
        id=uuid.uuid4(),
        fingerprint="fp-c",
        state=GitHubFindingGroupState.active,
        severity=FindingSeverity.warning,
        category=FindingCategory.bug,
        title="Leftover C",
        file_path="app/c.py",
    )
    compare_blocked_d = _group(
        id=uuid.uuid4(),
        fingerprint="fp-d",
        state=GitHubFindingGroupState.active,
        severity=FindingSeverity.warning,
        category=FindingCategory.bug,
        title="Blocked D",
        file_path="app/d.py",
        closure_blocked_reason="compare_failed",
    )

    all_pr_groups = [claim_a, claim_b, leftover_c, compare_blocked_d]
    ctx = _ctx([leftover_c], pr_active_groups=[leftover_c, compare_blocked_d], revision_number=2)
    rollup = build_pr_resolution_rollup(
        ctx,
        all_pr_groups,
        review_count=2,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=[leftover_c, compare_blocked_d],
        publishable_fingerprints={str(leftover_c.id)},
        collapsed_fingerprints=set(),
    )

    raised = rollup["raised_count"]
    resolved = rollup["resolved_count"]
    still_open_display = rollup["still_open_display"]
    hidden_total = (
        rollup["filter_snapshot"]["collapsed_hidden"]
        + rollup["filter_snapshot"]["orphan_never_inlined_hidden"]
        + rollup["filter_snapshot"]["compare_failed_hidden"]
    )

    assert raised == 4
    assert resolved == 2
    assert raised == resolved + still_open_display + hidden_total
    assert rollup["resolved_by_method"]["absent_and_addressed"] == 1
    assert rollup["resolved_by_method"]["judge_dismissed"] == 1
    assert rollup["resolved_by_method"]["path_removed"] == 0


def test_p3_historical_superseded_residual():
    """P3.3: 13 superseded + 10 active (dogfood #1 shape).
    raised_count == 10, resolved_count == 0.
    """
    superseded = [
        _group(
            id=uuid.uuid4(),
            fingerprint=f"superseded-{i}",
            state=GitHubFindingGroupState.superseded,
            title=f"Superseded {i}",
        )
        for i in range(13)
    ]
    active = [
        _group(
            id=uuid.uuid4(),
            fingerprint=f"active-{i}",
            state=GitHubFindingGroupState.active,
            title=f"Active {i}",
        )
        for i in range(10)
    ]

    all_pr_groups = superseded + active
    ctx = _ctx(active, pr_active_groups=active)
    rollup = build_pr_resolution_rollup(
        ctx,
        all_pr_groups,
        review_count=1,
        computed_at_revision_id=uuid.uuid4(),
        raw_pr_active_groups=active,
        publishable_fingerprints={str(g.id) for g in active},
        collapsed_fingerprints=set(),
    )

    assert rollup["raised_count"] == 10
    assert rollup["resolved_count"] == 0
    assert rollup["still_open_display"] == 10
