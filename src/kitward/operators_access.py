"""Strict-mode access enforcement for registered operators.

Registration alone changes nothing; enforcement is opt-in through the
``KITWARD_REQUIRE_OPERATOR=1`` environment variable and happens only
at CLI dispatch (and for ``restore``, which bypasses dispatch). The
registry itself lives in :mod:`kitward.operators`.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from kitward.errors import EnvironmentError_, NotFoundError, StateError, ValidationError
from kitward.operator_commands import _ADMIN_COMMANDS, _is_read
from kitward.store import Store
from kitward.validation import require_actor

ROLES: tuple[str, ...] = ("admin", "operator", "viewer")
STRICT_ENV_VAR = "KITWARD_REQUIRE_OPERATOR"

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"", "0", "false", "no", "off"})


def has_active_admin(store: Store) -> bool:
    row = store.fetch_one("SELECT id FROM operators WHERE role = 'admin' AND active = 1 LIMIT 1")
    return row is not None


def require_operator(
    store: Store,
    actor: str,
    *,
    write: bool = True,
    admin: bool = False,
) -> dict[str, Any]:
    """Return the active operator behind ``actor``, or refuse typed.

    Unknown actors raise ``operator_unknown``, deactivated ones
    ``operator_inactive``, viewers attempting a write
    ``operator_readonly``, and non-admins attempting an admin action
    ``operator_forbidden``. Reads still require a known, active
    operator: strict mode means no anonymous access at all.
    """
    cleaned = require_actor(actor)
    row = store.fetch_one("SELECT * FROM operators WHERE code = ?", (cleaned,))
    return require_row(row, cleaned, write=write, admin=admin)


def require_row(
    row: dict[str, Any] | None,
    cleaned_actor: str,
    *,
    write: bool,
    admin: bool,
) -> dict[str, Any]:
    if row is None:
        raise NotFoundError(
            f"actor {cleaned_actor!r} is not a registered operator", code="operator_unknown"
        )
    if not row["active"]:
        raise StateError(f"operator {cleaned_actor!r} is deactivated", code="operator_inactive")
    if admin and row["role"] != "admin":
        raise StateError(
            f"operator {cleaned_actor!r} with role {row['role']!r} may not do this; "
            "an admin is required",
            code="operator_forbidden",
        )
    if write and row["role"] == "viewer":
        raise StateError(
            f"operator {cleaned_actor!r} is a viewer and may not run write commands",
            code="operator_readonly",
        )
    return row


def strict_mode_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Whether ``KITWARD_REQUIRE_OPERATOR`` turns strict mode on.

    ``1`` (also ``true``/``yes``/``on``) enables it; unset, blank, ``0``
    (also ``false``/``no``/``off``) leaves it off. Any other value is
    refused rather than guessed at, so a mistyped setting cannot
    silently disable enforcement the operator believes is on.
    """
    source = os.environ if environ is None else environ
    raw = source.get(STRICT_ENV_VAR, "")
    # The environment always holds text; anything else is a caller bug
    # refused typed rather than guessed at, and a garbage value is
    # never echoed wholesale into the error message.
    if not isinstance(raw, str):
        raise ValidationError(f"{STRICT_ENV_VAR} must be 1 or 0", code="bad_require_operator")
    value = raw.strip().lower()
    if value in _TRUE_VALUES:
        return True
    if value in _FALSE_VALUES:
        return False
    raise ValidationError(f"{STRICT_ENV_VAR} must be 1 or 0", code="bad_require_operator")


def check_cli_access(
    store: Store,
    actor: str,
    command: str,
    action: str | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Enforce strict mode for one CLI command; call before dispatch.

    Returns ``None`` without touching the registry when strict mode is
    off, so default behaviour is byte-for-byte what it was. In strict
    mode returns the acting operator, or raises the typed refusals from
    :func:`require_operator`.

    Two deliberate openings: ``init`` always runs (it only creates or
    migrates the database, which must happen before anyone can be
    registered), and ``operator create`` runs unauthenticated only
    while no active admin exists yet, so the first admin can be
    bootstrapped. Once an admin exists, operator management is
    admin-only, and the last-admin guard in
    :func:`kitward.operators.deactivate_operator` keeps that window
    from reopening.
    """
    if not strict_mode_enabled(environ):
        return None
    # Classification is by name; a non-text command or action (an
    # unhashable one would crash the table lookups) is refused typed
    # rather than treated as an unclassified write.
    if not isinstance(command, str) or (action is not None and not isinstance(action, str)):
        raise ValidationError("command and action must be text", code="bad_command")
    if command == "init":
        return None
    if command == "operator" and action == "create" and not has_active_admin(store):
        return None
    if command in _ADMIN_COMMANDS or (command == "operator" and action in {"create", "deactivate"}):
        return require_operator(store, actor, write=True, admin=True)
    return require_operator(store, actor, write=not _is_read(command, action))


def check_restore_access(
    source: str | Path,
    actor: str,
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Enforce strict mode for ``restore``, which bypasses dispatch.

    The CLI restores without opening the destination database, so there
    is no store for :func:`check_cli_access` to check against. The
    registry that matters is the one inside the backup being restored:
    the actor must be an active admin there. The backup is opened
    read-only, so checking never migrates or otherwise modifies it. A
    backup from before the operators table existed has nobody
    registered, so every actor is ``operator_unknown`` in strict mode;
    restoring one is a deliberate break-glass act done with strict
    mode off.
    """
    if not strict_mode_enabled(environ):
        return None
    cleaned = require_actor(actor)
    if not isinstance(source, (str, Path)):
        raise EnvironmentError_("cannot open backup: source must be a path", code="db_open")
    path = Path(source)
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise EnvironmentError_(f"cannot open backup {path}: {exc}", code="db_open") from exc
    connection.row_factory = sqlite3.Row
    try:
        table = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'operators'"
        ).fetchone()
        # A backup from before the operators table existed simply has
        # nobody registered; a file whose schema cannot even be read is
        # a bad backup, reported as such rather than as an unknown actor.
        # Naming the columns makes a malformed operators table (missing
        # role/active) a sqlite error here, reported as bad_backup
        # below instead of crashing on a missing dict key later.
        rows = (
            connection.execute(
                "SELECT code, role, active FROM operators WHERE code = ? LIMIT 2", (cleaned,)
            ).fetchall()
            if table is not None
            else []
        )
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"backup {path} could not be read: {exc}", code="bad_backup"
        ) from exc
    finally:
        connection.close()
    # More than one row for the code means the backup's registry has
    # no uniqueness to trust; which row governs would be a guess.
    if len(rows) > 1:
        raise EnvironmentError_(
            f"backup {path} has duplicate operator rows for {cleaned!r}", code="bad_backup"
        )
    row = rows[0] if rows else None
    if row is not None and (
        row["role"] not in ROLES
        or not isinstance(row["active"], int)
        or row["active"] not in (0, 1)
    ):
        raise EnvironmentError_(
            f"backup {path} has a malformed operator row for {cleaned!r}", code="bad_backup"
        )
    return require_row(dict(row) if row is not None else None, cleaned, write=True, admin=True)
