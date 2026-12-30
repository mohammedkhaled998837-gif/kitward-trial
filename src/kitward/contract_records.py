"""Reading recorded contract-rate markers back, with re-validation.

Contracts are audit rows on the customer under ``contract_rate.recorded``.
Every field is re-validated on the way out: a marker written outside
:mod:`kitward.contract_rates` (or corrupted) must not surface as a
contract with figures nobody checked; unreadable markers are split out
and callers refuse to guess their terms.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import StateError, ValidationError
from kitward.markers import checked_cents, parse_detail
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.trend_support import guarded_moment
from kitward.validation import optional_text, require_code, require_int

# Contracts are audit rows under this action; see the module docstring.
CONTRACT_ACTION = "contract_rate.recorded"


moment = guarded_moment


def checked_pricing(
    percent: int | None, daily_rate_cents: int | None
) -> tuple[str, int | None, int | None]:
    """Exactly one pricing kind, validated; returns kind, percent, fixed."""
    if (percent is None) == (daily_rate_cents is None):
        raise ValidationError(
            "a contract needs exactly one of percent or daily_rate_cents",
            code="bad_contract",
        )
    if percent is not None:
        return "percent", require_int(percent, field="percent", minimum=1, maximum=90), None
    assert daily_rate_cents is not None  # exactly one kind, checked above
    return "fixed_daily", None, checked_cents(daily_rate_cents, field="daily_rate_cents")


def _parse_contract(row: dict[str, Any]) -> dict[str, Any] | None:
    """One audit row as a contract, or ``None`` when it cannot be read as one."""
    detail = parse_detail(row)
    if detail is None:
        return None
    try:
        category_code = require_code(detail["category_code"], field="category_code")
        kind, percent, daily_rate = checked_pricing(detail["percent"], detail["daily_rate_cents"])
        if detail["kind"] != kind:
            return None
        reference = detail["reference"]
        note = detail["note"]
        if not isinstance(reference, str) or not isinstance(note, str):
            return None
        reference = optional_text(reference, field="reference", max_length=100)
        note = optional_text(note, field="note", max_length=500)
        starts = moment(detail["starts_at"], field="starts_at")
        ends = moment(detail["ends_at"], field="ends_at")
        require_window(starts, ends, field="contract window")
    except (KeyError, ValidationError):
        return None
    return {
        "audit_id": int(row["id"]),
        "customer_code": row["code"],
        "customer_name": row["name"],
        "customer_blocked": bool(row["blocked"]),
        "category_code": category_code,
        "kind": kind,
        "percent": percent,
        "daily_rate_cents": daily_rate,
        "reference": reference,
        "note": note,
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "recorded_by": row["actor"],
        "recorded_at": row["created_at"],
        "_starts": starts,
        "_ends": ends,
    }


def contracts(
    store: Store, customer_id: int | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every recorded contract, split into readable and unreadable markers.

    One set-based read joined to the customer; the underscore-prefixed
    instants ride along for comparisons and are stripped before
    anything is returned to a caller.
    """
    sql = (
        "SELECT l.id, l.actor, l.detail, l.created_at, c.code, c.name, c.blocked "
        "FROM audit_log l JOIN customers c ON c.id = l.entity_id "
        "WHERE l.entity = 'customer' AND l.action = ?"
    )
    params: tuple[Any, ...] = (CONTRACT_ACTION,)
    if customer_id is not None:
        sql += " AND l.entity_id = ?"
        params = (CONTRACT_ACTION, customer_id)
    readable: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    for row in store.fetch_all(sql + " ORDER BY l.id", params):
        contract = _parse_contract(row)
        if contract is None:
            unreadable.append(row)
        else:
            readable.append(contract)
    readable.sort(
        key=lambda c: (
            str(c["customer_code"]),
            str(c["category_code"]),
            c["_starts"],
            int(c["audit_id"]),
        )
    )
    return readable, unreadable


def public(contract: dict[str, Any], *, as_of: datetime) -> dict[str, Any]:
    """One contract as returned to callers, with its state at ``as_of``."""
    if as_of < contract["_starts"]:
        state = "upcoming"
    elif as_of < contract["_ends"]:
        state = "active"
    else:
        state = "expired"
    return {key: value for key, value in contract.items() if not key.startswith("_")} | {
        "state": state
    }


def refuse_unreadable(customer: dict[str, Any], unreadable: list[dict[str, Any]]) -> None:
    if unreadable:
        raise StateError(
            f"customer {customer['code']!r} has an unreadable contract record "
            f"(audit row {unreadable[0]['id']}); refusing to guess its terms",
            code="contract_record_corrupt",
        )
