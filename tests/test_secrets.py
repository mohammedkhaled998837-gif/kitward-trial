"""Secret resolution: backend chain, redaction, fail-closed errors."""

from __future__ import annotations

import os
import pickle
import sys
import types
from pathlib import Path

import pytest

from conftest import raises_code
from kitward import secrets
from kitward.errors import ValidationError

NAME = "KITWARD_SENTRY_DSN"
DSN = "https://public@example.invalid/1"


def _write_secret(path: Path, value: str, mode: int = 0o600) -> Path:
    path.write_text(value, encoding="utf-8")
    path.chmod(mode)
    return path


def _fake_keyring(monkeypatch: pytest.MonkeyPatch, store: dict[tuple[str, str], object]) -> None:
    module = types.ModuleType("keyring")

    def get_password(service: str, username: str) -> object:
        return store.get((service, username))

    module.get_password = get_password  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", module)


def test_secret_value_redacts_every_rendering() -> None:
    value = secrets.SecretValue(f"  {DSN}  ")
    assert value.reveal() == DSN
    assert repr(value) == "SecretValue([redacted])"
    assert str(value) == "SecretValue([redacted])"
    assert f"{value}" == "[redacted]"
    assert f"{value:>20}" == "          [redacted]"
    assert DSN not in repr([value])
    assert bool(value) is True
    assert value == secrets.SecretValue(DSN)
    assert value != secrets.SecretValue("https://other@example.invalid/2")
    assert value != DSN
    with pytest.raises(TypeError):
        hash(value)
    with pytest.raises(TypeError):
        pickle.dumps(value)


@pytest.mark.parametrize("bad", ["", "   ", None, 42, b"bytes"])
def test_secret_value_refuses_blank_and_non_text(bad: object) -> None:
    with raises_code(ValidationError, "bad_secret"):
        secrets.SecretValue(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", ["", "lower", "1ABC", "HAS-DASH", "HAS SPACE", "A" * 129, None, 7])
def test_secret_names_are_checked(bad: object) -> None:
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(bad, environ={})  # type: ignore[arg-type]


def test_env_backend_plain_and_absent() -> None:
    assert secrets.get_secret(NAME, environ={}) is None
    assert secrets.get_secret(NAME, environ={NAME: "  "}) is None
    value = secrets.get_secret(NAME, environ={NAME: f" {DSN} "})
    assert value is not None and value.reveal() == DSN


def test_env_file_pointer_and_both_set_refused(tmp_path: Path) -> None:
    mounted = _write_secret(tmp_path / "dsn", f"{DSN}\n")
    value = secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})
    assert value is not None and value.reveal() == DSN
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={NAME: DSN, f"{NAME}_FILE": str(mounted)})


@pytest.mark.parametrize(
    "content,mode",
    [
        ("", 0o600),
        ("   \n", 0o600),
        pytest.param(
            DSN,
            0o644,
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666"),
        ),
        pytest.param(
            DSN,
            0o640,
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows mode bits always read 0666"),
        ),
        ("x" * 20_000, 0o600),
    ],
)
def test_mounted_file_bar_is_enforced(tmp_path: Path, content: str, mode: int) -> None:
    mounted = _write_secret(tmp_path / "dsn", content, mode)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(mounted)})


def test_mounted_file_missing_directory_and_binary(tmp_path: Path) -> None:
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(tmp_path / "absent")})
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(tmp_path)})
    binary = tmp_path / "binary"
    binary.write_bytes(b"\xff\xfe\x00")
    binary.chmod(0o600)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={f"{NAME}_FILE": str(binary)})


def test_file_dir_backend_both_spellings(tmp_path: Path) -> None:
    _write_secret(tmp_path / NAME.lower(), DSN)
    env = {"KITWARD_SECRETS_DIR": str(tmp_path)}
    assert secrets.secret_backends(env) == ("file", "env")
    value = secrets.get_secret(NAME, environ=env)
    assert value is not None and value.reveal() == DSN
    # Absent from the mount falls through to the environment.
    env[NAME] = "https://env@example.invalid/3"
    assert secrets.get_secret("OTHER_SECRET", environ=env) is None
    _write_secret(tmp_path / NAME, "https://upper@example.invalid/4")
    if os.path.samefile(tmp_path / NAME, tmp_path / NAME.lower()):
        # Windows and macOS filesystems do not distinguish case: the
        # second write replaced the one mounted file, so there is
        # still a single secret and it is the upper value.
        value = secrets.get_secret(NAME, environ=env)
        assert value is not None
        assert value.reveal() == "https://upper@example.invalid/4"
    else:
        # Two genuinely different files stay ambiguous.
        with raises_code(ValidationError, "bad_secret"):
            secrets.get_secret(NAME, environ=env)


def test_file_dir_case_insensitive_spellings_are_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate Windows/macOS on Linux: both spellings exist as paths
    # but name one file, so the mount holds one secret, not two.
    _write_secret(tmp_path / NAME.lower(), DSN)
    _write_secret(tmp_path / NAME, DSN)
    monkeypatch.setattr(os.path, "samefile", lambda first, second: True)
    env = {"KITWARD_SECRETS_DIR": str(tmp_path)}
    value = secrets.get_secret(NAME, environ=env)
    assert value is not None and value.reveal() == DSN

    # A pair that cannot be compared is not one file: the ambiguity
    # refusal stands instead of guessing.
    def uncomparable(first: object, second: object) -> bool:
        raise OSError("cannot compare")

    monkeypatch.setattr(os.path, "samefile", uncomparable)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ=env)


def test_file_backend_configured_but_unusable_never_falls_back(tmp_path: Path) -> None:
    env = {"KITWARD_SECRET_BACKEND": "file,env", NAME: DSN}
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ=env)
    env["KITWARD_SECRETS_DIR"] = str(tmp_path / "absent")
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ=env)


def test_keyring_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_keyring(monkeypatch, {("kitward", NAME): DSN, ("custom", NAME): "custom-dsn"})
    env = {"KITWARD_SECRET_BACKEND": "keyring,env", NAME: "env-dsn"}
    value = secrets.get_secret(NAME, environ=env)
    assert value is not None and value.reveal() == DSN
    env["KITWARD_KEYRING_SERVICE"] = "custom"
    value = secrets.get_secret(NAME, environ=env)
    assert value is not None and value.reveal() == "custom-dsn"
    # Absent (or blank) in the keyring falls through to the environment.
    _fake_keyring(monkeypatch, {("kitward", NAME): "  "})
    env.pop("KITWARD_KEYRING_SERVICE")
    value = secrets.get_secret(NAME, environ=env)
    assert value is not None and value.reveal() == "env-dsn"


def test_keyring_missing_or_broken_never_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"KITWARD_SECRET_BACKEND": "keyring,env", NAME: DSN}
    monkeypatch.setitem(sys.modules, "keyring", None)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ=env)

    broken = types.ModuleType("keyring")

    def explode(service: str, username: str) -> object:
        raise RuntimeError(f"backend detail for {username}")

    broken.get_password = explode  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "keyring", broken)
    with raises_code(ValidationError, "bad_secret") as caught:
        secrets.get_secret(NAME, environ=env)
    assert "backend detail" not in caught.value.message

    _fake_keyring(monkeypatch, {("kitward", NAME): 42})
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ=env)
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={**env, "KITWARD_KEYRING_SERVICE": "two words"})


@pytest.mark.parametrize("configured", ["vault", "env,env", "env,,file", ",", "keyring,unknown"])
def test_backend_chain_is_checked(configured: str) -> None:
    with raises_code(ValidationError, "bad_secret"):
        secrets.secret_backends({"KITWARD_SECRET_BACKEND": configured})


def test_backend_chain_defaults_and_order() -> None:
    assert secrets.secret_backends({}) == ("env",)
    assert secrets.secret_backends({"KITWARD_SECRET_BACKEND": "  "}) == ("env",)
    assert secrets.secret_backends({"KITWARD_SECRET_BACKEND": " Keyring , FILE , env "}) == (
        "keyring",
        "file",
        "env",
    )


def test_require_secret_and_non_text_environment() -> None:
    value = secrets.require_secret(NAME, environ={NAME: DSN})
    assert value.reveal() == DSN
    with raises_code(ValidationError, "bad_secret"):
        secrets.require_secret(NAME, environ={})
    with raises_code(ValidationError, "bad_secret"):
        secrets.get_secret(NAME, environ={NAME: 42})  # type: ignore[dict-item]


def test_lookup_rereads_backend_each_time(tmp_path: Path) -> None:
    mounted = _write_secret(tmp_path / NAME, DSN)
    env = {"KITWARD_SECRETS_DIR": str(tmp_path)}
    first = secrets.get_secret(NAME, environ=env)
    _write_secret(mounted, "https://rotated@example.invalid/5")
    second = secrets.get_secret(NAME, environ=env)
    assert first is not None and first.reveal() == DSN
    assert second is not None and second.reveal().startswith("https://rotated@")


def test_symlinked_mount_is_followed(tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("no symlink support")
    target = _write_secret(tmp_path / "target", DSN)
    link = tmp_path / NAME
    link.symlink_to(target)
    value = secrets.get_secret(NAME, environ={"KITWARD_SECRETS_DIR": str(tmp_path)})
    assert value is not None and value.reveal() == DSN
