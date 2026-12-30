"""Operators: the people whose codes may act as the CLI actor.

Every mutation already records an actor string in the audit trail. An
operator row gives that string an identity and a role:

- ``admin`` may do everything, including managing operators.
- ``operator`` may run day-to-day write commands.
- ``viewer`` may only run read commands.

Registration alone changes nothing. Enforcement is opt-in through the
``KITWARD_REQUIRE_OPERATOR=1`` environment variable and happens only in
CLI dispatch (see :func:`check_cli_access`); domain functions keep
accepting any non-blank actor, so library use and existing scripts are
unaffected until an installation deliberately turns strict mode on.

Actor matching is exact and case-sensitive: the actor string must equal
an active operator's code. This is attribution hardening, not
authentication -- anyone who can run the CLI can pass ``--actor`` -- so
the database file and the host account remain the security boundary.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.operator_commands import _ADMIN_COMMANDS as _ADMIN_COMMANDS
from kitward.operator_commands import _READ_ACTIONS as _READ_ACTIONS
from kitward.operator_commands import _READ_COMMANDS as _READ_COMMANDS
from kitward.operators_access import ROLES, STRICT_ENV_VAR
from kitward.operators_access import check_cli_access as check_cli_access
from kitward.operators_access import check_restore_access as check_restore_access
from kitward.operators_access import require_operator as require_operator
from kitward.operators_access import strict_mode_enabled as strict_mode_enabled
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code, require_text

__all__ = [
    "ROLES",
    "STRICT_ENV_VAR",
    "check_cli_access",
    "check_restore_access",
    "create_operator",
    "deactivate_operator",
    "get_operator",
    "list_operators",
    "require_operator",
    "strict_mode_enabled",
]


def _now() -> str:
    return format_instant(utc_now())


def _operator_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="operator code")
    row = store.fetch_one("SELECT * FROM operators WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no operator with code {cleaned!r}", code="operator_not_found")
    return row


def create_operator(
    store: Store,
    actor: str,
    code: str,
    name: str,
    role: str = "operator",
) -> dict[str, Any]:
    """Register an active operator; the code is the actor string they use."""
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="operator code")
    cleaned_name = require_text(name, field="operator name")
    # Hand-checked without rendering the value: an absurd role (say an
    # integer with thousands of digits) must be refused typed, not
    # crash formatting it into the error message.
    if role not in ROLES:
        raise ValidationError(f"role must be one of {', '.join(ROLES)}", code="bad_choice")
    cleaned_role = role
    with store.transaction() as conn:
        if store.fetch_one("SELECT id FROM operators WHERE code = ?", (cleaned_code,)):
            raise ConflictError(
                f"operator code {cleaned_code!r} is already in use", code="duplicate_code"
            )
        cursor = conn.execute(
            "INSERT INTO operators(code, name, role, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (cleaned_code, cleaned_name, cleaned_role, _now()),
        )
        store.audit(
            actor,
            "operator.create",
            "operator",
            cursor.lastrowid,
            f"{cleaned_code} ({cleaned_role})",
        )
        return _operator_row(store, cleaned_code)


def get_operator(store: Store, code: str) -> dict[str, Any]:
    return _operator_row(store, code)


def list_operators(store: Store, include_inactive: bool = False) -> list[dict[str, Any]]:
    """Operators ordered by code; inactive ones only when asked for."""
    if include_inactive:
        return store.fetch_all("SELECT * FROM operators ORDER BY code")
    return store.fetch_all("SELECT * FROM operators WHERE active = 1 ORDER BY code")


def deactivate_operator(store: Store, actor: str, code: str) -> dict[str, Any]:
    """Stop an operator acting in strict mode; their audit history stays.

    Deactivating an already inactive operator is a no-op. The last
    active admin cannot be deactivated: that would leave strict mode
    with nobody able to manage operators, and reopen the bootstrap
    window that exists only before the first admin is created.
    """
    actor = require_actor(actor)
    with store.transaction() as conn:
        operator = _operator_row(store, code)
        if not operator["active"]:
            return operator
        if operator["role"] == "admin":
            others = store.fetch_one(
                "SELECT COUNT(*) AS n FROM operators "
                "WHERE role = 'admin' AND active = 1 AND id <> ?",
                (operator["id"],),
            )
            if others is None or int(others["n"]) == 0:
                raise ConflictError(
                    "the last active admin cannot be deactivated; create another admin first",
                    code="last_admin",
                )
        conn.execute("UPDATE operators SET active = 0 WHERE id = ?", (operator["id"],))
        store.audit(
            actor, "operator.deactivate", "operator", int(operator["id"]), str(operator["code"])
        )
        return _operator_row(store, str(operator["code"]))
