# backend/app/core/sentry.py
"""Centralized Sentry initialization — FastAPI + Celery share one module."""

from __future__ import annotations

import os

import sentry_sdk
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Image build writes the deploy git SHA here. A blank SENTRY_RELEASE in
# --env-file overrides the image ENV; this file is not an environment variable.
BAKED_SENTRY_RELEASE_PATH = "/app/sentry_release"


class _BakedRelease:
    """Image release file. Warn-once state stays on the instance, not a module flag."""

    def __init__(self) -> None:
        self._unreadable_warned = False

    def read(self) -> str | None:
        path = BAKED_SENTRY_RELEASE_PATH
        if not os.path.isfile(path):
            return None
        try:
            with open(path, encoding="utf-8") as handle:
                raw = handle.read()
        except (OSError, UnicodeError) as exc:
            self._warn_unreadable(path, exc)
            return None
        baked = raw.strip()
        return baked or None

    def _warn_unreadable(self, path: str, exc: OSError | UnicodeError) -> None:
        if self._unreadable_warned:
            return
        self._unreadable_warned = True
        logger.warning(
            "sentry_baked_release_unreadable",
            extra={"path": path, "error": str(exc)},
        )


_baked_release = _BakedRelease()


def should_capture_sentry() -> bool:
    if not settings.sentry_dsn:
        return False
    if settings.environment == "test" and not settings.sentry_enable_in_test:
        return False
    return True


def resolve_sentry_release() -> str | None:
    """Deploy SHA from the environment, then the image file. Never app_version."""
    env_release = (os.getenv("SENTRY_RELEASE") or "").strip()
    if env_release:
        return env_release
    return _baked_release.read()


def _hide_blank_sentry_release_env() -> str | None:
    """Remove a blank SENTRY_RELEASE for the duration of SDK init.

    sentry-sdk replaces ``release=None`` with ``os.environ["SENTRY_RELEASE"]`` when
    that value is non-empty. Whitespace is non-empty and is not a deploy SHA.
    The caller restores the original value so the process environment is unchanged.
    """
    raw = os.environ.get("SENTRY_RELEASE")
    if raw is None or raw.strip():
        return None
    os.environ.pop("SENTRY_RELEASE", None)
    return raw


def init_sentry() -> None:
    """Initialize Sentry once per process. No-op when DSN is unset."""
    if not should_capture_sentry():
        return

    hidden_release = _hide_blank_sentry_release_env()
    try:
        _init_sentry_sdk()
    finally:
        if hidden_release is not None:
            os.environ["SENTRY_RELEASE"] = hidden_release


def _init_sentry_sdk() -> None:
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.environment,
        release=resolve_sentry_release(),
        send_default_pii=settings.sentry_send_default_pii,
        enable_logs=True,
        traces_sample_rate=(
            settings.sentry_traces_sample_rate_debug
            if settings.environment == "development"
            else settings.sentry_traces_sample_rate_prod
        ),
        integrations=[
            FastApiIntegration(),
            CeleryIntegration(),
            LoggingIntegration(
                level="INFO",
                event_level="ERROR",
            ),
        ],
    )


def capture_exception(exc: BaseException) -> None:
    """Capture to Sentry when DSN is configured (respects test env gate)."""
    if not should_capture_sentry():
        return
    sentry_sdk.capture_exception(exc)
