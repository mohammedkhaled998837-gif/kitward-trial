"""Support layer for preventive service plans.

Plan row loading, identifier and stored-value checking, the due
judgement for one plan, and the covering-order lookup live here; the
register operations and order generation stay in
:mod:`kitward.service_plans`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.markers import stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_int


def plan_row(store: Store, plan_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT p.*, a.code AS asset_code, a.status AS asset_status, "
        "a.meter_hours AS meter_hours FROM service_plans p "
        "JOIN assets a ON a.id = p.asset_id WHERE p.id = ?",
        (plan_id,),
    )
    if row is None:
        raise NotFoundError(f"no service plan with id {plan_id}", code="service_plan_not_found")
    return row


def checked_plan_id(plan_id: int) -> int:
    return require_int(plan_id, field="plan_id", minimum=1, maximum=2**63 - 1)


def stored_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    """A stored integer column, refusing corrupt non-integers typed.

    Direct writes can put text or a float in an integer column (the
    CHECK still passes, as text sorts above integers); converting with
    ``int()`` would crash raw or silently truncate, so refuse instead.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"stored {field} is corrupt", code="service_plan_corrupt")
    if not minimum <= value <= maximum:
        raise ValidationError(f"stored {field} is corrupt", code="service_plan_corrupt")
    return value


def stored_done(value: Any) -> datetime:
    """The stored last-done instant, refusing corrupt values typed."""
    if not isinstance(value, str):
        raise ValidationError("stored last_done_at is corrupt", code="bad_time")
    try:
        # stored_moment refuses fractional seconds instead of truncating
        # them on the read path, matching registration.
        return stored_moment(value, field="last_done_at")
    except ValidationError:
        # Never render the stored text: it may be arbitrarily long.
        raise ValidationError("stored last_done_at is corrupt", code="bad_time") from None


def due_entry(plan: dict[str, Any], as_of: datetime) -> dict[str, Any] | None:
    """The due report row for one active plan, or None when not yet due."""
    interval_days = stored_int(plan["interval_days"], "interval_days", 1, 3650)
    try:
        due_at: datetime | None = stored_done(plan["last_done_at"]) + timedelta(days=interval_days)
    except OverflowError:
        # Due past the last representable instant: not due by time at
        # any representable as_of, though the meter may still be due.
        due_at = None
    meter_hours = stored_int(plan["meter_hours"], "meter_hours", 0, 2**63 - 1)
    meter_since = meter_hours - stored_int(plan["last_meter"], "last_meter", 0, 2**63 - 1)
    reasons: list[str] = []
    if due_at is not None and due_at <= as_of:
        reasons.append("time")
    interval_meter = plan["interval_meter"]
    if interval_meter is not None:
        interval_meter = stored_int(interval_meter, "interval_meter", 1, 2**63 - 1)
        if meter_since >= interval_meter:
            reasons.append("meter")
    if not reasons:
        return None
    return {
        **plan,
        "due_at": format_instant(due_at) if due_at is not None else None,
        "reasons": reasons,
        "days_overdue": (
            max((as_of - due_at).days, 0) if due_at is not None and "time" in reasons else 0
        ),
        "meter_since": meter_since,
        "meter_overdue": (
            meter_since - int(interval_meter)
            if interval_meter is not None and "meter" in reasons
            else 0
        ),
    }


def open_covering_order(store: Store, plan: dict[str, Any]) -> dict[str, Any] | None:
    return store.fetch_one(
        "SELECT id, status FROM maintenance_orders "
        "WHERE asset_id = ? AND kind = ? AND status IN ('scheduled', 'in_progress') "
        "ORDER BY starts_at, id LIMIT 1",
        (plan["asset_id"], plan["name"]),
    )
