# backend/tests/unit/test_sentry.py
"""Sentry helper gates — no network calls when DSN unset."""

import os
from contextlib import ExitStack
from unittest.mock import patch

import pytest

from app.core import sentry as sentry_module


@pytest.mark.parametrize(
    ("dsn", "environment", "enable_in_test", "expected"),
    [
        (None, "development", False, False),
        ("https://example@o0.ingest.sentry.io/1", "development", False, True),
        ("https://example@o0.ingest.sentry.io/1", "test", False, False),
        ("https://example@o0.ingest.sentry.io/1", "test", True, True),
    ],
)
def test_should_capture_sentry(dsn, environment, enable_in_test, expected):
    with patch.object(sentry_module.settings, "sentry_dsn", dsn):
        with patch.object(sentry_module.settings, "environment", environment):
            with patch.object(sentry_module.settings, "sentry_enable_in_test", enable_in_test):
                assert sentry_module.should_capture_sentry() is expected


def test_capture_exception_noop_without_dsn():
    with patch.object(sentry_module, "should_capture_sentry", return_value=False):
        with patch.object(sentry_module.sentry_sdk, "capture_exception") as capture:
            sentry_module.capture_exception(RuntimeError("boom"))
            capture.assert_not_called()


def test_capture_exception_forwards_when_enabled():
    exc = RuntimeError("boom")
    with patch.object(sentry_module, "should_capture_sentry", return_value=True):
        with patch.object(sentry_module.sentry_sdk, "capture_exception") as capture:
            sentry_module.capture_exception(exc)
            capture.assert_called_once_with(exc)


def test_init_sentry_skips_without_dsn():
    with patch.object(sentry_module, "should_capture_sentry", return_value=False):
        with patch.object(sentry_module.sentry_sdk, "init") as init:
            sentry_module.init_sentry()
            init.assert_not_called()


def test_init_sentry_calls_sdk_when_enabled():
    with patch.object(sentry_module, "should_capture_sentry", return_value=True):
        with patch.object(sentry_module.settings, "sentry_dsn", "https://example@o0.ingest.sentry.io/1"):
            with patch.object(sentry_module.settings, "environment", "development"):
                with patch.object(sentry_module.settings, "app_version", "1.0.0"):
                    with patch.object(sentry_module.settings, "sentry_send_default_pii", False):
                        with patch.object(sentry_module.settings, "sentry_traces_sample_rate_debug", 1.0):
                            with patch.object(sentry_module.settings, "sentry_traces_sample_rate_prod", 0.1):
                                with patch.object(sentry_module.sentry_sdk, "init") as init:
                                    sentry_module.init_sentry()
                                    init.assert_called_once()
                                    assert init.call_args.kwargs["dsn"] == "https://example@o0.ingest.sentry.io/1"


def _patch_enabled_sentry(stack: ExitStack, *, send_default_pii: bool = False):
    stack.enter_context(patch.object(sentry_module, "should_capture_sentry", return_value=True))
    stack.enter_context(
        patch.object(
            sentry_module.settings,
            "sentry_dsn",
            "https://example@o0.ingest.sentry.io/1",
        )
    )
    stack.enter_context(patch.object(sentry_module.settings, "environment", "production"))
    stack.enter_context(patch.object(sentry_module.settings, "app_version", "1.0.0"))
    stack.enter_context(
        patch.object(sentry_module.settings, "sentry_send_default_pii", send_default_pii)
    )
    stack.enter_context(patch.object(sentry_module.settings, "sentry_traces_sample_rate_debug", 1.0))
    stack.enter_context(patch.object(sentry_module.settings, "sentry_traces_sample_rate_prod", 0.1))
    return stack.enter_context(patch.object(sentry_module.sentry_sdk, "init"))


def _init_release(monkeypatch, tmp_path, *, env: str | None, baked: str | None, send_default_pii: bool = False):
    if env is None:
        monkeypatch.delenv("SENTRY_RELEASE", raising=False)
    else:
        monkeypatch.setenv("SENTRY_RELEASE", env)
    baked_path = tmp_path / "sentry_release"
    if baked is not None:
        baked_path.write_text(baked, encoding="utf-8")
    monkeypatch.setattr(sentry_module, "BAKED_SENTRY_RELEASE_PATH", str(baked_path))
    seen: dict[str, object] = {}

    def _capture(**kwargs: object) -> None:
        seen["env"] = os.environ.get("SENTRY_RELEASE")
        seen["kwargs"] = kwargs

    with ExitStack() as stack:
        init = _patch_enabled_sentry(stack, send_default_pii=send_default_pii)
        init.side_effect = _capture
        sentry_module.init_sentry()
    return seen


def test_init_sentry_release_uses_stripped_env_over_baked_file(monkeypatch, tmp_path):
    seen = _init_release(monkeypatch, tmp_path, env="  envsha  ", baked="bakedsha\n")
    assert seen["kwargs"]["release"] == "envsha"
    assert seen["kwargs"]["release"] != "1.0.0"
    assert seen["env"] == "  envsha  "


def test_init_sentry_release_uses_baked_file_when_env_unset(monkeypatch, tmp_path):
    seen = _init_release(monkeypatch, tmp_path, env=None, baked="bakedsha\n")
    assert seen["kwargs"]["release"] == "bakedsha"


@pytest.mark.parametrize("env_value", ["", "   ", "\n\t"])
def test_init_sentry_release_uses_baked_file_when_env_blank(monkeypatch, tmp_path, env_value):
    seen = _init_release(monkeypatch, tmp_path, env=env_value, baked="bakedsha\n")
    assert seen["kwargs"]["release"] == "bakedsha"
    assert seen["env"] is None
    assert os.environ.get("SENTRY_RELEASE") == env_value


@pytest.mark.parametrize("env_value", [None, "", "  \n"])
@pytest.mark.parametrize("baked", [None, "  \n"])
def test_init_sentry_release_is_none_without_env_or_baked_sha(
    monkeypatch, tmp_path, env_value, baked
):
    seen = _init_release(monkeypatch, tmp_path, env=env_value, baked=baked)
    assert seen["kwargs"]["release"] is None
    assert seen["env"] is None
    if env_value is None:
        assert "SENTRY_RELEASE" not in os.environ
    else:
        assert os.environ.get("SENTRY_RELEASE") == env_value


def test_init_sentry_send_default_pii_comes_from_settings(monkeypatch, tmp_path):
    seen = _init_release(
        monkeypatch,
        tmp_path,
        env="envsha",
        baked=None,
        send_default_pii=True,
    )
    assert seen["kwargs"]["send_default_pii"] is True
    assert seen["kwargs"]["release"] == "envsha"


@pytest.mark.parametrize(
    "exc",
    [PermissionError(13, "Permission denied"), UnicodeError("codec failed")],
)
def test_unreadable_baked_release_warns_once_and_falls_back_to_none(monkeypatch, exc):
    monkeypatch.delenv("SENTRY_RELEASE", raising=False)
    monkeypatch.setattr(sentry_module, "_baked_release", sentry_module._BakedRelease())
    with ExitStack() as stack:
        init = _patch_enabled_sentry(stack)
        stack.enter_context(patch.object(sentry_module.os.path, "isfile", return_value=True))
        stack.enter_context(patch("builtins.open", side_effect=exc))
        warning = stack.enter_context(patch.object(sentry_module.logger, "warning"))
        sentry_module.init_sentry()
        sentry_module.init_sentry()
    assert [call.kwargs["release"] for call in init.call_args_list] == [None, None]
    warning.assert_called_once()
    assert warning.call_args.args[0] == "sentry_baked_release_unreadable"
    assert warning.call_args.kwargs["extra"]["error"]
