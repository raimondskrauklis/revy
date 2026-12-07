# backend/app/services/github_compare_patches.py
"""GitHub compare patches — shared helper for judge and resolution metrics."""
from __future__ import annotations

from dataclasses import dataclass, field

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import NotFoundError, RateLimitedError, ServiceUnavailableError
from app.core.logging import get_logger
from app.integrations.github_api import compare_commits
from app.models.github_installation import GitHubInstallationORM
from app.models.github_pull_request import GitHubPullRequestORM, GitHubPullRequestRevisionORM
from app.models.github_repository import GitHubRepositoryORM

logger = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ComparePatchesResult:
    patches_by_file: dict[str, str]
    compare_failed: bool
    removed_paths: frozenset[str] = frozenset()
    deleted_paths: frozenset[str] = frozenset()
    renamed_from_paths: frozenset[str] = frozenset()
    renamed_paths: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CompareReviewContext:
    patches_by_file: dict[str, str]
    changed_files: tuple[str, ...]
    omitted_files: list[str]
    compare_failed: bool
    github_installation_id: int | None = None
    owner: str | None = None
    repo_name: str | None = None


async def fetch_compare_patches(
    session: AsyncSession,
    *,
    pull_request: GitHubPullRequestORM,
    base_sha: str | None,
    head_sha: str | None,
    log_event: str = "compare_patches_failed",
    skip_when_same_sha: bool = True,
) -> ComparePatchesResult:
    """Load per-file patches for a base/head SHA pair."""
    if not base_sha or not head_sha:
        return ComparePatchesResult({}, False, frozenset())
    if skip_when_same_sha and base_sha == head_sha:
        return ComparePatchesResult({}, False, frozenset())

    repository = await session.get(GitHubRepositoryORM, pull_request.repository_id)
    installation = await session.get(GitHubInstallationORM, pull_request.installation_id)
    if repository is None or installation is None:
        return ComparePatchesResult({}, False, frozenset())

    owner, repo_name = repository.full_name.split("/", 1)
    async with httpx.AsyncClient(timeout=120.0) as client:
        try:
            compare = await compare_commits(
                client,
                github_installation_id=installation.github_installation_id,
                owner=owner,
                repo=repo_name,
                base_sha=base_sha,
                head_sha=head_sha,
            )
        except (httpx.HTTPError, OSError, NotFoundError, RateLimitedError, ServiceUnavailableError) as exc:
            logger.warning(
                log_event,
                extra={
                    "pull_request_id": str(pull_request.id),
                    "base_sha": base_sha,
                    "head_sha": head_sha,
                    "error": str(exc),
                },
            )
            return ComparePatchesResult({}, True, frozenset())

    patches = {item.filename: item.patch for item in compare.files if item.patch}
    deleted_paths = frozenset(compare.deleted_paths)
    renamed_from_paths = frozenset(compare.renamed_from_paths)
    removed_paths = frozenset(compare.paths_to_remove)
    return ComparePatchesResult(
        patches,
        False,
        removed_paths,
        deleted_paths,
        renamed_from_paths,
        {item.previous_filename: item.filename for item in compare.files
         if item.status == "renamed" and item.previous_filename},
    )


async def fetch_compare_patches_by_file(
    session: AsyncSession,
    *,
    pull_request: GitHubPullRequestORM,
    revision: GitHubPullRequestRevisionORM,
) -> dict[str, str]:
    """Load per-file patches for a revision (same base/head pair as review ingest)."""
    result = await fetch_compare_patches(
        session,
        pull_request=pull_request,
        base_sha=revision.base_sha,
        head_sha=revision.head_sha,
        log_event="judge_compare_patches_failed",
        skip_when_same_sha=False,
    )
    return result.patches_by_file


async def fetch_compare_review_context(
    session: AsyncSession,
    *,
    pull_request: GitHubPullRequestORM,
    revision: GitHubPullRequestRevisionORM,
    client: httpx.AsyncClient,
) -> CompareReviewContext:
    """Compare patches + changed/omitted file lists for engineering context and judge."""
    from app.services.github_review import build_unified_diff

    if not revision.base_sha or not revision.head_sha:
        return CompareReviewContext({}, (), [], False)

    repository = await session.get(GitHubRepositoryORM, pull_request.repository_id)
    installation = await session.get(GitHubInstallationORM, pull_request.installation_id)
    if repository is None or installation is None:
        return CompareReviewContext({}, (), [], False)

    owner, repo_name = repository.full_name.split("/", 1)
    try:
        compare = await compare_commits(
            client,
            github_installation_id=installation.github_installation_id,
            owner=owner,
            repo=repo_name,
            base_sha=revision.base_sha,
            head_sha=revision.head_sha,
        )
    except (httpx.HTTPError, OSError, NotFoundError, RateLimitedError, ServiceUnavailableError) as exc:
        logger.warning(
            "judge_compare_review_context_failed",
            extra={
                "pull_request_id": str(pull_request.id),
                "base_sha": revision.base_sha,
                "head_sha": revision.head_sha,
                "error": str(exc),
            },
        )
        return CompareReviewContext(
            {},
            (),
            [],
            True,
            github_installation_id=installation.github_installation_id,
            owner=owner,
            repo_name=repo_name,
        )

    patches = {item.filename: item.patch for item in compare.files if item.patch}
    changed_files = compare.paths_to_index
    _, _, omitted_files = build_unified_diff(compare.files)
    return CompareReviewContext(
        patches_by_file=patches,
        changed_files=changed_files,
        omitted_files=omitted_files,
        compare_failed=False,
        github_installation_id=installation.github_installation_id,
        owner=owner,
        repo_name=repo_name,
    )
