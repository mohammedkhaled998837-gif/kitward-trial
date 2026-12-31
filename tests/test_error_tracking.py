"""Error tracking: capture payloads, hooks and Sentry initialisation.

Split from test_observability.py; the logger-cleanup fixture stays
there and is imported so it is defined exactly once.
"""

from __future__ import annotations

import io
import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from kitward.errors import ConflictError, ValidationError
from kitward.observability import (
    capture_error,
    configure_logging,
    init_error_tracking,
    register_error_hook,
)
from test_observability import clean_kitward_logger

__all__ = ["clean_kitward_logger"]


@pytest.fixture(autouse=True)
def _no_secret_backend_config(monkeypatch: pytest.MonkeyPatch) -> None:
    # DSN resolution goes through kitward.secrets; keep the ambient
    # backend configuration out of these tests unless one sets it.
    for variable in ("KITWARD_SECRET_BACKEND", "KITWARD_SECRETS_DIR", "KITWARD_KEYRING_SERVICE"):
        monkeypatch.delenv(variable, raising=False)


# ---------------------------------------------------------------------------
# Error tracking
# ---------------------------------------------------------------------------


def test_capture_error_logs_structured_payload_and_returns_it() -> None:
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    error = ConflictError("asset already booked", code="booking_conflict")

    payload = capture_error(error, {"command": "reservation confirm", "error_code": "spoofed"})

    assert payload == {
        "command": "reservation confirm",
        "event": "error_captured",
        "error_type": "ConflictError",
        "error_code": "booking_conflict",
        "message": "asset already booked",
        "exit_status": 1,
    }
    logged = json.loads(stream.getvalue())
    assert logged["level"] == "ERROR"
    assert logged["logger"] == "kitward.observability"
    assert logged["event"] == "error_captured"
    assert logged["error_code"] == "booking_conflict"
    assert logged["command"] == "reservation confirm"
    assert "ConflictError" in logged["exception"]


def test_capture_error_for_unexpected_exception() -> None:
    stream = io.StringIO()
    configure_logging("info", "text", stream=stream)

    payload = capture_error(RuntimeError("disk vanished"))

    assert payload["error_code"] == "unexpected"
    assert payload["error_type"] == "RuntimeError"
    assert "exit_status" not in payload
    assert "ERROR kitward.observability error_captured" in stream.getvalue()


def test_error_hooks_receive_payload_and_broken_hook_is_skipped() -> None:
    configure_logging("info", "json", stream=io.StringIO())
    seen: list[dict[str, object]] = []

    def broken(payload: dict[str, object]) -> None:
        raise RuntimeError("tracker down")

    register_error_hook(broken)
    register_error_hook(seen.append)
    payload = capture_error(ValidationError("bad window", code="bad_window"))

    assert seen == [payload]
    assert seen[0]["error_code"] == "bad_window"


def test_init_error_tracking_without_dsn_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.delenv("KITWARD_SENTRY_DSN_FILE", raising=False)
    assert init_error_tracking() is False
    assert init_error_tracking("  ") is False
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", "  ")
    assert init_error_tracking() is False


def _fake_sentry(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    import sys
    import types

    calls: dict[str, object] = {}
    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda **kwargs: calls.update(init=kwargs)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    return calls


def _secret_file(tmp_path: Path, content: str, mode: int = 0o600) -> Path:
    path = tmp_path / "sentry-dsn"
    path.write_text(content, encoding="utf-8")
    path.chmod(mode)
    return path


def _refused_secret_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    content: str,
    mode: int = 0o600,
    *,
    clear_env: bool = True,
) -> ValidationError:
    """Init refuses this secret file and never reaches Sentry init."""
    calls = _fake_sentry(monkeypatch)
    path = _secret_file(tmp_path, content, mode)
    if clear_env:
        monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(path))
    with pytest.raises(ValidationError) as caught:
        init_error_tracking()
    assert "init" not in calls
    return caught.value


def test_init_error_tracking_reads_dsn_from_mounted_secret_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_sentry(monkeypatch)
    dsn = "https://filekey@example.invalid/2"
    # A trailing newline is how secret managers mount the value.
    path = _secret_file(tmp_path, dsn + "\n")
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(path))
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    try:
        assert init_error_tracking() is True
        payload = capture_error(RuntimeError("boom"), {"command": "health"}, quiet=True)
    finally:
        init_error_tracking("")
    assert calls["init"] == {
        "dsn": dsn,
        "traces_sample_rate": None,
        "data_collection": {"user_info": False, "http_bodies": []},
    }
    assert dsn not in stream.getvalue()
    assert "filekey" not in json.dumps(payload)


def test_init_error_tracking_follows_symlink_to_mounted_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Kubernetes secret volumes expose the value through a symlink.
    calls = _fake_sentry(monkeypatch)
    target = _secret_file(tmp_path, "https://linkkey@example.invalid/3\n")
    link = tmp_path / "mounted-dsn"
    link.symlink_to(target)
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(link))
    try:
        assert init_error_tracking() is True
    finally:
        init_error_tracking("")
    init = calls["init"]
    assert isinstance(init, dict)
    assert init["dsn"] == "https://linkkey@example.invalid/3"


def test_init_error_tracking_refuses_both_dsn_sources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KITWARD_SENTRY_DSN", "https://envkey@example.invalid/1")
    caught = _refused_secret_file(
        monkeypatch, tmp_path, "https://filekey@example.invalid/2\n", clear_env=False
    )
    assert "filekey" not in str(caught)
    assert "envkey" not in str(caught)


@pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666")
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o777])
def test_init_error_tracking_refuses_secret_file_open_to_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: int
) -> None:
    caught = _refused_secret_file(
        monkeypatch, tmp_path, "https://openkey@example.invalid/4\n", mode
    )
    assert "owner-only" in str(caught)
    assert "openkey" not in str(caught)


@pytest.mark.parametrize(
    "content",
    ["", "  \n", "not a dsn\n", "https://a@example.invalid/1\nhttps://b@example.invalid/2\n"],
)
def test_init_error_tracking_refuses_secret_file_without_one_dsn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str
) -> None:
    caught = _refused_secret_file(monkeypatch, tmp_path, content)
    if content.strip():
        assert content.strip() not in str(caught)


def test_init_error_tracking_refuses_missing_or_directory_secret_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_sentry(monkeypatch)
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    for target in (tmp_path / "absent", tmp_path):
        monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(target))
        with pytest.raises(ValidationError):
            init_error_tracking()
    assert "init" not in calls


@pytest.mark.skipif(
    not hasattr(os, "geteuid"),
    reason="Windows Python has no os.geteuid, so a secret file's owner "
    "cannot be checked there and is left to the directory's access "
    "controls; the simulated-Windows test below pins that behaviour",
)
def test_init_error_tracking_refuses_secret_file_owned_by_someone_else(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_sentry(monkeypatch)
    path = _secret_file(tmp_path, "https://otherkey@example.invalid/5\n")
    real_stat = os.stat

    class ForeignStat:
        def __init__(self, info: os.stat_result) -> None:
            self._info = info
            self.st_mode = info.st_mode
            self.st_uid = info.st_uid + 1
            self.st_size = info.st_size

    def foreign_stat(target: object, *args: object, **kwargs: object) -> ForeignStat:
        return ForeignStat(real_stat(target, *args, **kwargs))  # type: ignore[arg-type]

    monkeypatch.setattr("kitward.secrets._stat", foreign_stat)
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(path))
    with pytest.raises(ValidationError) as caught:
        init_error_tracking()
    assert "init" not in calls
    assert "otherkey" not in str(caught.value)


def test_secret_file_owner_not_checked_without_geteuid(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Simulated Windows: no os.geteuid, so neither the owner nor the
    # mode bits can be checked and both are left to the directory's
    # access controls. The same foreign-owned file the test above
    # refuses on POSIX is read here, plainly by design.
    calls = _fake_sentry(monkeypatch)
    path = _secret_file(tmp_path, "https://otherkey@example.invalid/5\n")
    real_stat = os.stat

    class ForeignStat:
        def __init__(self, info: os.stat_result) -> None:
            self._info = info
            self.st_mode = info.st_mode
            self.st_uid = info.st_uid + 1
            self.st_size = info.st_size

    def foreign_stat(target: object, *args: object, **kwargs: object) -> ForeignStat:
        return ForeignStat(real_stat(target, *args, **kwargs))  # type: ignore[arg-type]

    monkeypatch.setattr("kitward.secrets._stat", foreign_stat)
    monkeypatch.delattr(os, "geteuid", raising=False)
    monkeypatch.delenv("KITWARD_SENTRY_DSN", raising=False)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(path))
    try:
        assert init_error_tracking() is True
    finally:
        init_error_tracking("")
    init = calls["init"]
    assert isinstance(init, dict)
    assert init["dsn"] == "https://otherkey@example.invalid/5"


def test_explicit_dsn_argument_ignores_secret_file_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_sentry(monkeypatch)
    monkeypatch.setenv("KITWARD_SENTRY_DSN_FILE", str(tmp_path / "absent"))
    try:
        assert init_error_tracking("https://argkey@example.invalid/6") is True
    finally:
        init_error_tracking("")
    init = calls["init"]
    assert isinstance(init, dict)
    assert init["dsn"] == "https://argkey@example.invalid/6"


def test_init_error_tracking_reads_dsn_from_secret_file_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _fake_sentry(monkeypatch)
    mounted = tmp_path / "kitward_sentry_dsn"
    mounted.write_text("https://dirkey@example.invalid/7\n", encoding="utf-8")
    mounted.chmod(0o600)
    monkeypatch.setenv("KITWARD_SECRETS_DIR", str(tmp_path))
    # The default chain is file,env: the mount wins over a plain
    # environment value the operator may have left behind.
    monkeypatch.setenv("KITWARD_SENTRY_DSN", "https://envkey@example.invalid/1")
    monkeypatch.delenv("KITWARD_SENTRY_DSN_FILE", raising=False)
    try:
        assert init_error_tracking() is True
    finally:
        init_error_tracking("")
    init = calls["init"]
    assert isinstance(init, dict)
    assert init["dsn"] == "https://dirkey@example.invalid/7"


def test_init_error_tracking_reads_dsn_from_keyring_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    calls = _fake_sentry(monkeypatch)
    asked: list[tuple[str, str]] = []
    fake_keyring = types.ModuleType("keyring")

    def get_password(service: str, name: str) -> str:
        asked.append((service, name))
        return "https://ringkey@example.invalid/8"

    fake_keyring.get_password = get_password  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.setenv("KITWARD_SECRET_BACKEND", "keyring,env")
    monkeypatch.setenv("KITWARD_SENTRY_DSN", "https://envkey@example.invalid/1")
    monkeypatch.delenv("KITWARD_SENTRY_DSN_FILE", raising=False)
    try:
        assert init_error_tracking() is True
    finally:
        init_error_tracking("")
    assert asked == [("kitward", "KITWARD_SENTRY_DSN")]
    init = calls["init"]
    assert isinstance(init, dict)
    assert init["dsn"] == "https://ringkey@example.invalid/8"


def test_configured_secret_backend_never_falls_back_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    calls = _fake_sentry(monkeypatch)
    # The keyring backend is configured but its package is missing;
    # the plain environment DSN must not quietly take over.
    monkeypatch.setitem(sys.modules, "keyring", None)
    monkeypatch.setenv("KITWARD_SECRET_BACKEND", "keyring,env")
    monkeypatch.setenv("KITWARD_SENTRY_DSN", "https://envkey@example.invalid/1")
    monkeypatch.delenv("KITWARD_SENTRY_DSN_FILE", raising=False)
    with pytest.raises(ValidationError) as caught:
        init_error_tracking()
    assert "init" not in calls
    assert "envkey" not in str(caught.value)

    monkeypatch.setenv("KITWARD_SECRET_BACKEND", "vault")
    with pytest.raises(ValidationError):
        init_error_tracking()
    assert "init" not in calls


def test_init_error_tracking_forwards_captured_errors_to_sentry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types
    from contextlib import contextmanager

    calls: dict[str, object] = {"extras": {}}

    class FakeScope:
        def set_extra(self, key: str, value: object) -> None:
            extras = calls["extras"]
            assert isinstance(extras, dict)
            extras[key] = value

    @contextmanager
    def fake_new_scope() -> Iterator[FakeScope]:
        yield FakeScope()

    fake = types.ModuleType("sentry_sdk")
    fake.init = lambda **kwargs: calls.update(init=kwargs)  # type: ignore[attr-defined]
    fake.new_scope = fake_new_scope  # type: ignore[attr-defined]
    fake.capture_exception = lambda error: calls.update(captured=error)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    configure_logging("info", "json", stream=io.StringIO())
    try:
        assert init_error_tracking("https://public@example.invalid/1") is True
        error = ConflictError("double booked", code="booking_conflict")
        capture_error(error, {"command": "reservation confirm"})
    finally:
        init_error_tracking("")

    # sentry-sdk 3 removed send_default_pii; PII collection is off via
    # data_collection and tracing is off via traces_sample_rate=None.
    assert calls["init"] == {
        "dsn": "https://public@example.invalid/1",
        "traces_sample_rate": None,
        "data_collection": {"user_info": False, "http_bodies": []},
    }
    assert calls["captured"] is error
    extras = calls["extras"]
    assert isinstance(extras, dict)
    assert extras["error_code"] == "booking_conflict"
    assert extras["command"] == "reservation confirm"


def test_capture_error_context_cannot_spoof_exit_status() -> None:
    configure_logging("info", "json", stream=io.StringIO())
    payload = capture_error(RuntimeError("boom"), {"exit_status": 0, "message": "spoofed"})
    assert "exit_status" not in payload
    assert payload["message"] == "boom"


def test_capture_error_quiet_suppresses_hook_failure_logging() -> None:
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)

    def broken(payload: dict[str, object]) -> None:
        raise RuntimeError("tracker down")

    register_error_hook(broken)
    capture_error(RuntimeError("boom"), quiet=True)
    assert stream.getvalue() == ""


def test_sentry_dsn_never_reaches_logs_or_error_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    # The DSN is the only secret Kitward reads; it must stay in the
    # environment and out of every log line and captured payload.
    dsn = "https://publickey@o0.ingest.example.invalid/1"
    monkeypatch.setenv("KITWARD_SENTRY_DSN", dsn)
    stream = io.StringIO()
    configure_logging("info", "json", stream=stream)
    payload = capture_error(RuntimeError("boom"), {"command": "health"})
    assert dsn not in stream.getvalue()
    assert dsn not in json.dumps(payload)
    assert "publickey" not in stream.getvalue()


def test_init_error_tracking_rejects_non_text_and_invalid_dsn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys
    import types

    with pytest.raises(ValidationError):
        init_error_tracking(10**5000)  # type: ignore[arg-type]

    fake = types.ModuleType("sentry_sdk")

    def bad_init(**kwargs: object) -> None:
        raise ValueError(f"bad dsn {kwargs['dsn']}")

    fake.init = bad_init  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentry_sdk", fake)
    with pytest.raises(ValidationError) as caught:
        init_error_tracking("https://secretkey@example.invalid/1")
    # The DSN is a secret; the SDK's complaint must not echo it back.
    assert "secretkey" not in str(caught.value)


def test_capture_error_context_cannot_crash_or_spoof() -> None:
    configure_logging("info", "json", stream=io.StringIO())
    payload = capture_error(
        RuntimeError("boom"),
        {
            "exc_info": True,
            "level": "INFO",
            "timestamp": "1970-01-01T00:00:00Z",
            "logger": "fake",
            "exception": "fake traceback",
            "command": "health",
        },
    )
    assert payload["command"] == "health"
    for spoofed in ("exc_info", "level", "timestamp", "logger", "exception"):
        assert spoofed not in payload
    with pytest.raises(ValidationError):
        capture_error(RuntimeError("boom"), {1: "a"})  # type: ignore[dict-item]
    with pytest.raises(ValidationError):
        capture_error(RuntimeError("boom"), [("a", 1)])  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        capture_error("boom")  # type: ignore[arg-type]


def test_capture_error_huge_message_is_not_rendered() -> None:
    configure_logging("info", "json", stream=io.StringIO())
    payload = capture_error(RuntimeError(10**5000))
    assert payload["error_code"] == "unexpected"
    assert "5000" not in payload["message"]


def test_register_error_hook_rejects_non_callable() -> None:
    with pytest.raises(ValidationError):
        register_error_hook(42)  # type: ignore[arg-type]
