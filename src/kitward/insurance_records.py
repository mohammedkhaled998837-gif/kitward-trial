"""Insurance policy marker records: parsing and loading the register.

Policies live as audit markers (see :mod:`kitward.insurance`); this
module is the read side of that convention. A marker whose detail
cannot be read back as a well-formed policy is never guessed at: it
comes back in the unreadable list beside the readable policies, and
callers that must not risk a hidden overlap refuse through
:func:`refuse_unreadable`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import StateError, ValidationError
from kitward.markers import Instant, asset_row, checked_cents, parse_detail, stored_moment
from kitward.reports_support import checked_window_pair
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_text

# Policies are audit rows under this action; see kitward.insurance.
POLICY_ACTION = "insurance.policy_recorded"

# An expiry horizon beyond ten years is a typo, not a planning window.
MAX_WITHIN_DAYS = 3650

_ASSET_COLUMNS = "a.id, a.code, a.name, a.status, d.code AS depot_code"


def moment(value: Instant | None, *, field: str) -> datetime:
    return stored_moment(value, field=field)


def asset(store: Store, asset_code: str) -> dict[str, Any]:
    return asset_row(store, asset_code, columns=_ASSET_COLUMNS)


def policy_fields(
    insurer: str, policy_number: str, premium: int, excess: int, starts: datetime, ends: datetime
) -> dict[str, Any]:
    """The six policy fields every surface states, in stated order."""
    return {
        "insurer": insurer,
        "policy_number": policy_number,
        "premium_cents": premium,
        "excess_cents": excess,
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
    }


def parse_policy(row: dict[str, Any]) -> dict[str, Any] | None:
    """One audit row as a policy, or ``None`` when it cannot be read as one.

    Every field is re-validated on the way out: a marker written
    outside this module (or corrupted) must not surface as a policy
    with figures nobody checked.
    """
    detail = parse_detail(row)
    if detail is None:
        return None
    try:
        insurer = require_text(detail["insurer"], field="insurer", max_length=200)
        policy_number = require_text(detail["policy_number"], field="policy_number", max_length=100)
        premium = checked_cents(detail["premium_cents"], field="premium_cents")
        excess = checked_cents(detail["excess_cents"], field="excess_cents")
        starts, ends = checked_window_pair(
            detail["starts_at"], detail["ends_at"], moment, window_field="policy window"
        )
    except (KeyError, ValidationError):
        return None
    return {
        "audit_id": int(row["id"]),
        "asset_code": row["code"],
        "asset_name": row["name"],
        "depot_code": row["depot_code"],
        "asset_status": row["status"],
        **policy_fields(insurer, policy_number, premium, excess, starts, ends),
        "recorded_by": row["actor"],
        "recorded_at": row["created_at"],
        "_starts": starts,
        "_ends": ends,
    }


def policies(
    store: Store, asset_id: int | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every recorded policy, split into readable and unreadable markers.

    One set-based read joined to the asset, oldest window first; the
    underscore-prefixed instants ride along for comparisons and are
    stripped before anything is returned to a caller.
    """
    sql = (
        "SELECT l.id, l.actor, l.detail, l.created_at, a.code, a.name, "
        "a.status, d.code AS depot_code FROM audit_log l "
        "JOIN assets a ON a.id = l.entity_id JOIN depots d ON d.id = a.depot_id "
        "WHERE l.entity = 'asset' AND l.action = ?"
    )
    params: tuple[Any, ...] = (POLICY_ACTION,)
    if asset_id is not None:
        sql += " AND l.entity_id = ?"
        params = (POLICY_ACTION, asset_id)
    readable: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    for row in store.fetch_all(sql + " ORDER BY l.id", params):
        policy = parse_policy(row)
        if policy is None:
            unreadable.append(row)
        else:
            readable.append(policy)
    readable.sort(key=lambda p: (str(p["asset_code"]), p["_starts"], int(p["audit_id"])))
    return readable, unreadable


def public(policy: dict[str, Any], *, as_of: datetime) -> dict[str, Any]:
    """One policy as returned to callers, with its state at ``as_of``."""
    if as_of < policy["_starts"]:
        state = "upcoming"
    elif as_of < policy["_ends"]:
        state = "active"
    else:
        state = "expired"
    return {key: value for key, value in policy.items() if not key.startswith("_")} | {
        "state": state
    }


def refuse_unreadable(asset: dict[str, Any], unreadable: list[dict[str, Any]]) -> None:
    if unreadable:
        raise StateError(
            f"asset {asset['code']!r} has an unreadable insurance record "
            f"(audit row {unreadable[0]['id']}); refusing to guess its cover",
            code="insurance_record_corrupt",
        )
