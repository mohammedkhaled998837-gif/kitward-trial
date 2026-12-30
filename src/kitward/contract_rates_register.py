"""Recording, listing and expiry of contract rates.

The register side of :mod:`kitward.contract_rates`: recording one
contract as an audit marker (overlap for the same customer and
category refused inside the write transaction), listing recorded
contracts with state judged at an instant, and the renewal warning
list of contracts in force ending within a horizon. Marker reading
and re-validation live in :mod:`kitward.contract_records`; pricing a
hire at contract rates lives in :mod:`kitward.contract_rates`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.contract_records import CONTRACT_ACTION
from kitward.contract_records import checked_pricing as _checked_pricing
from kitward.contract_records import contracts as _contracts
from kitward.contract_records import moment as _moment
from kitward.contract_records import public as _public
from kitward.contract_records import refuse_unreadable as _refuse_unreadable
from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.markers import Instant, write_marker
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, overlaps, require_window
from kitward.validation import checked_optional_text as _checked_text
from kitward.validation import require_actor, require_code, require_int

# An expiry horizon beyond ten years is a typo, not a planning window.
MAX_WITHIN_DAYS = 3650


def _required_moment(value: Instant, *, field: str) -> datetime:
    # _moment defaults None to now for as_of judging; a contract
    # boundary is stated or refused, never silently today.
    if value is None:
        raise ValidationError(f"{field} must be an instant", code="bad_time")
    return _moment(value, field=field)


def customer_row(store: Store, customer_code: str) -> dict[str, Any]:
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT id, code, name, blocked FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    return row


def _category_row(store: Store, category_code: str) -> dict[str, Any]:
    code = require_code(category_code, field="category_code")
    row = store.fetch_one("SELECT id, code, name FROM categories WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no category with code {code!r}", code="category_not_found")
    return row


def record_contract(
    store: Store,
    actor: str,
    customer_code: str,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    percent: int | None = None,
    daily_rate_cents: int | None = None,
    reference: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Record one contract; overlap for the same pair is refused.

    Exactly one of ``percent`` or ``daily_rate_cents`` prices it.
    A refusal writes nothing.
    """
    actor = require_actor(actor)
    kind, checked_percent, checked_daily = _checked_pricing(percent, daily_rate_cents)
    reference = _checked_text(reference, field="reference", max_length=100)
    note = _checked_text(note, field="note", max_length=500)
    starts = _required_moment(starts_at, field="starts_at")
    ends = _required_moment(ends_at, field="ends_at")
    require_window(starts, ends, field="contract window")
    with store.transaction():
        customer = customer_row(store, customer_code)
        category = _category_row(store, category_code)
        existing, unreadable = _contracts(store, int(customer["id"]))
        _refuse_unreadable(customer, unreadable)
        for contract in existing:
            if contract["category_code"] != category["code"]:
                continue
            if overlaps(starts, ends, contract["_starts"], contract["_ends"]):
                raise ConflictError(
                    f"customer {customer['code']!r} already has a "
                    f"{category['code']!r} contract from {contract['starts_at']} "
                    f"to {contract['ends_at']}",
                    code="contract_overlap",
                )
        detail = {
            "category_code": category["code"],
            "kind": kind,
            "percent": checked_percent,
            "daily_rate_cents": checked_daily,
            "reference": reference,
            "note": note,
            "starts_at": format_instant(starts),
            "ends_at": format_instant(ends),
        }
        write_marker(store, actor, CONTRACT_ACTION, "customer", int(customer["id"]), detail)
        row = store.fetch_one(
            "SELECT id, created_at FROM audit_log WHERE entity = 'customer' "
            "AND entity_id = ? AND action = ? ORDER BY id DESC LIMIT 1",
            (int(customer["id"]), CONTRACT_ACTION),
        )
        assert row is not None  # the row just written, inside its transaction
        recorded = {
            "audit_id": int(row["id"]),
            "customer_code": customer["code"],
            "customer_name": customer["name"],
            "customer_blocked": bool(customer["blocked"]),
            **detail,
            "recorded_by": actor,
            "recorded_at": row["created_at"],
            "_starts": starts,
            "_ends": ends,
        }
        return _public(recorded, as_of=utc_now())


def list_contracts(
    store: Store,
    customer_code: str | None = None,
    category_code: str | None = None,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """Recorded contracts, optionally filtered, state judged at ``as_of``.

    Ordered by customer, category, then window start. An unknown
    customer or category filter is an error, not an empty list.
    Unreadable markers are counted, never listed as contracts.
    """
    moment = _moment(as_of, field="as_of")
    customer_id: int | None = None
    if customer_code is not None:
        customer_id = int(customer_row(store, customer_code)["id"])
    category: str | None = None
    if category_code is not None:
        category = str(_category_row(store, category_code)["code"])
    contracts, unreadable = _contracts(store, customer_id)
    if category is not None:
        contracts = [c for c in contracts if c["category_code"] == category]
    return {
        "as_of": format_instant(moment),
        "contracts": [_public(contract, as_of=moment) for contract in contracts],
        "count": len(contracts),
        "unreadable_records": len(unreadable),
    }


def expiring_contracts(
    store: Store,
    *,
    within_days: int = 30,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """Contracts in force at ``as_of`` ending within ``within_days``.

    Ending exactly at the horizon is included; already-ended or
    upcoming contracts are not expiring. ``days_remaining`` is exact,
    and ``renewal_recorded`` names whether a later contract for the
    same pair is already registered.
    """
    moment = _moment(as_of, field="as_of")
    days = require_int(within_days, field="within_days", minimum=0, maximum=MAX_WITHIN_DAYS)
    try:
        horizon = moment + timedelta(days=days)
    except OverflowError:
        raise ValidationError(
            "as_of plus within_days is beyond the last representable instant",
            code="bad_time",
        ) from None
    contracts, unreadable = _contracts(store)
    expiring: list[dict[str, Any]] = []
    for contract in contracts:
        if not contract["_starts"] <= moment < contract["_ends"] <= horizon:
            continue
        remaining = contract["_ends"] - moment
        renewal = any(
            other["customer_code"] == contract["customer_code"]
            and other["category_code"] == contract["category_code"]
            and other["_starts"] >= contract["_ends"]
            for other in contracts
        )
        expiring.append(
            _public(contract, as_of=moment)
            | {
                "days_remaining": remaining.days,
                "seconds_remaining": int(remaining.total_seconds()),
                "renewal_recorded": renewal,
            }
        )
    expiring.sort(
        key=lambda c: (str(c["ends_at"]), str(c["customer_code"]), str(c["category_code"]))
    )
    return {
        "as_of": format_instant(moment),
        "within_days": days,
        "contracts": expiring,
        "count": len(expiring),
        "unrenewed_count": sum(1 for c in expiring if not c["renewal_recorded"]),
        "unreadable_records": len(unreadable),
    }
