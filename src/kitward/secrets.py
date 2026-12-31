"""Secret resolution through an operator-managed secret manager.

Kitward reads very few secrets (today only the optional Sentry DSN),
but a secret should not have to live in a shell profile or a service
unit. :func:`get_secret` resolves a named secret through an ordered
chain of read-only backends, so the operator chooses where secrets
live and Kitward only ever reads them:

``keyring``
    The operating-system credential store (macOS Keychain, Windows
    Credential Manager, a Secret Service keyring on Linux) through
    the optional ``keyring`` package (the ``secrets`` extra).
    Provision with ``python -m keyring set kitward KITWARD_SENTRY_DSN``;
    the service name defaults to ``kitward`` and can be overridden
    with ``KITWARD_KEYRING_SERVICE``.
``file``
    A directory of mounted secret files, one file per secret, named
    after the secret (``KITWARD_SENTRY_DSN`` or the lowercase
    ``kitward_sentry_dsn``). This is the shape Docker secrets,
    Kubernetes secret volumes and systemd credentials
    (``LoadCredential=`` with
    ``KITWARD_SECRETS_DIR=$CREDENTIALS_DIRECTORY``) all present.
    Point ``KITWARD_SECRETS_DIR`` at the mount.
``env``
    The process environment: ``<NAME>_FILE`` naming a mounted secret
    file, or the plain ``<NAME>`` variable. Setting both is refused
    rather than guessing which secret the operator meant. This is
    the fallback, and the only backend used when nothing else is
    configured, so environment-only setups keep working unchanged.

The chain is configured with ``KITWARD_SECRET_BACKEND`` as a
comma-separated list in resolution order, for example
``KITWARD_SECRET_BACKEND=keyring,env``. When it is unset the chain is
``file,env`` if ``KITWARD_SECRETS_DIR`` is set and plain ``env``
otherwise. A backend that is configured but unusable (the ``keyring``
package missing, no OS keyring answering, the secrets directory
absent) is a typed error, never a silent fallback: falling back
could quietly pick up a stale environment value the operator thought
they had replaced. A secret that is simply absent from a backend
falls through to the next one, and a blank value counts as absent in
the keyring and the plain environment variable. A mounted file that
is present but empty, oversized, not text, or readable by anyone but
its owner is an error, not an absence: the operator mounted
something, and guessing past it would hide the misconfiguration.

Resolved values come back as :class:`SecretValue`, whose ``repr``,
``str`` and ``format`` are all ``[redacted]``; the plaintext is
available only through an explicit :meth:`SecretValue.reveal` call,
so a secret cannot leak through a log line, an error message or a
formatted string by accident. Nothing is cached: every lookup
re-reads the backend, so a rotated secret is picked up by the next
lookup. Kitward never writes secrets; provisioning and rotation stay
with the operator's secret manager.
"""

from __future__ import annotations

import hmac
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kitward.errors import ValidationError

_stat = os.stat

BACKEND_ENV = "KITWARD_SECRET_BACKEND"
SECRETS_DIR_ENV = "KITWARD_SECRETS_DIR"
KEYRING_SERVICE_ENV = "KITWARD_KEYRING_SERVICE"
DEFAULT_KEYRING_SERVICE = "kitward"
KNOWN_BACKENDS = ("keyring", "file", "env")

_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
# A secret is a short credential; anything larger is not a mounted
# secret but a misdirected file, and reading it whole is waste.
_MAX_SECRET_FILE_BYTES = 16_384


class SecretError(ValidationError):
    """A configured secret backend could not be used as configured."""

    code = "bad_secret"


class SecretValue:
    """A resolved secret that redacts itself in every rendering.

    The plaintext is reachable only through :meth:`reveal`. Equality
    is constant-time and only ever against another ``SecretValue``;
    comparing against plain text is refused by returning
    ``NotImplemented``, so a secret is never silently compared with a
    string that might be logged beside it.
    """

    __slots__ = ("_value",)
    __hash__ = None  # type: ignore[assignment]

    def __init__(self, value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise SecretError("a secret value must be non-blank text")
        self._value = value.strip()

    def reveal(self) -> str:
        """The plaintext, for the one call site that must use it."""
        return self._value

    def __repr__(self) -> str:
        return "SecretValue([redacted])"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return format("[redacted]", spec)

    def __bool__(self) -> bool:
        return True

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SecretValue):
            return NotImplemented
        return hmac.compare_digest(self._value, other._value)

    def __reduce__(self) -> Any:
        raise TypeError("a SecretValue cannot be pickled")


def _checked_name(name: object) -> str:
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        raise SecretError(
            "a secret name must be uppercase letters, digits and "
            "underscores, starting with a letter"
        )
    return name


def _environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _setting(environ: Mapping[str, str], variable: str) -> str:
    """One configuration variable, stripped; blank means unset."""
    value = environ.get(variable, "")
    if not isinstance(value, str):
        raise SecretError(f"{variable} must be text")
    return value.strip()


def secret_backends(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The configured backend chain, in resolution order.

    ``KITWARD_SECRET_BACKEND`` names the chain explicitly; unknown,
    repeated or empty entries are refused rather than skipped, so a
    typo cannot silently drop the backend the operator meant to use.
    """
    env = _environ(environ)
    configured = _setting(env, BACKEND_ENV)
    if not configured:
        if _setting(env, SECRETS_DIR_ENV):
            return ("file", "env")
        return ("env",)
    chain = tuple(part.strip().lower() for part in configured.split(","))
    if any(not part for part in chain):
        raise SecretError(f"{BACKEND_ENV} must not contain empty entries")
    unknown = [part for part in chain if part not in KNOWN_BACKENDS]
    if unknown:
        raise SecretError(
            f"{BACKEND_ENV} names an unknown backend; "
            f"known backends are {', '.join(KNOWN_BACKENDS)}"
        )
    if len(set(chain)) != len(chain):
        raise SecretError(f"{BACKEND_ENV} must not repeat a backend")
    return chain


def _from_keyring(name: str, environ: Mapping[str, str]) -> SecretValue | None:
    service = _setting(environ, KEYRING_SERVICE_ENV) or DEFAULT_KEYRING_SERVICE
    if any(character.isspace() for character in service) or len(service) > 128:
        raise SecretError(f"{KEYRING_SERVICE_ENV} must be one short name")
    try:
        import keyring  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SecretError(
            "the keyring secret backend is configured but the keyring "
            "package is not installed (install the secrets extra)"
        ) from exc
    try:
        value = keyring.get_password(service, name)
    except Exception as exc:
        # The backend's complaint can carry account detail; name the
        # failure, never echo it.
        raise SecretError("the operating-system keyring could not be read") from exc
    if value is None:
        return None
    if not isinstance(value, str):
        raise SecretError("the operating-system keyring returned a non-text secret")
    if not value.strip():
        return None
    return SecretValue(value)


def _read_secret_file(path: Path, description: str) -> SecretValue:
    """One mounted secret file, owner-only and bounded.

    A symlink to the file is fine, as Kubernetes secret mounts are;
    the target must be a regular file with no group or other
    permission bits, owned by the effective user, where the
    platform reports one. Windows Python has no ``os.geteuid`` and
    its permission bits always read 0666, so there neither owner
    nor mode can be checked and both are left to the directory's
    access controls. The content is never echoed in an
    error.
    """
    try:
        info = _stat(path)
    except OSError as exc:
        raise SecretError(f"{description} does not name a readable secret file") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SecretError(f"{description} does not name a regular secret file")
    geteuid = getattr(os, "geteuid", None)
    wrong_owner = geteuid is not None and info.st_uid != geteuid()
    exposed = geteuid is not None and bool(stat.S_IMODE(info.st_mode) & 0o077)
    if wrong_owner or exposed:
        raise SecretError(f"{description} secret file must be owner-only (0600 or stricter)")
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_SECRET_FILE_BYTES + 1)
    except OSError as exc:
        raise SecretError(f"{description} secret file could not be read") from exc
    if len(raw) > _MAX_SECRET_FILE_BYTES:
        raise SecretError(f"{description} secret file is too large to hold a secret")
    try:
        value = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise SecretError(f"{description} secret file does not hold text") from exc
    if not value:
        raise SecretError(f"{description} secret file is empty")
    return SecretValue(value)


def _same_file(first: Path, second: Path) -> bool:
    """Whether two spellings name one file, as on Windows and macOS.

    Their filesystems do not distinguish case, so a mount holding a
    single ``kitward_sentry_dsn`` also answers to ``KITWARD_SENTRY_DSN``
    and the two spellings are one secret, not two. Two genuinely
    different files stay ambiguous and are refused by the caller; a
    pair that cannot be compared (a dangling symlink) is not the
    same file either, so the refusal stands.
    """
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _from_file_dir(name: str, environ: Mapping[str, str]) -> SecretValue | None:
    directory = _setting(environ, SECRETS_DIR_ENV)
    if not directory:
        raise SecretError(f"the file secret backend is configured but {SECRETS_DIR_ENV} is not set")
    base = Path(directory)
    if not base.is_dir():
        raise SecretError(f"{SECRETS_DIR_ENV} does not name a directory")
    upper = base / name
    lower = base / name.lower()
    present = [path for path in (upper, lower) if path.exists() or path.is_symlink()]
    if len(present) > 1 and not _same_file(upper, lower):
        raise SecretError(
            f"{SECRETS_DIR_ENV} holds both {name} and {name.lower()}; "
            "keep only one so the current secret is unambiguous"
        )
    if not present:
        return None
    return _read_secret_file(present[0], SECRETS_DIR_ENV)


def _from_env(name: str, environ: Mapping[str, str]) -> SecretValue | None:
    plain = _setting(environ, name)
    pointer = _setting(environ, f"{name}_FILE")
    if plain and pointer:
        raise SecretError(
            f"set only one of {name} and {name}_FILE; both set does not say which secret is current"
        )
    if pointer:
        return _read_secret_file(Path(pointer), f"{name}_FILE")
    if plain:
        return SecretValue(plain)
    return None


_BACKENDS = {"keyring": _from_keyring, "file": _from_file_dir, "env": _from_env}


def get_secret(name: str, *, environ: Mapping[str, str] | None = None) -> SecretValue | None:
    """Resolve one secret, or ``None`` when no backend holds it.

    Backends are consulted in configured order; the first that holds
    the secret wins. A configured-but-unusable backend raises
    :class:`SecretError` instead of falling through, so a broken
    secret manager can never quietly resurrect a stale value from a
    later backend.
    """
    checked = _checked_name(name)
    env = _environ(environ)
    for backend in secret_backends(env):
        value = _BACKENDS[backend](checked, env)
        if value is not None:
            return value
    return None


def require_secret(name: str, *, environ: Mapping[str, str] | None = None) -> SecretValue:
    """Resolve one secret that must exist; absence is a typed error."""
    value = get_secret(name, environ=environ)
    if value is None:
        raise SecretError(f"the {name} secret is not configured in any backend")
    return value
