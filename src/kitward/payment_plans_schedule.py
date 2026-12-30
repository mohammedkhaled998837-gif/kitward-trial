"""Instalment schedule building and caller-schedule validation.

The pure half of payment plans: splitting a balance into exact-cent
dated instalments, and validating a schedule the caller kept from
creation time back into (due, amount) pairs. Nothing here touches the
store; :mod:`kitward.payment_plans` owns the ledger side.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.errors import ValidationError
from kitward.money import format_money, split_evenly
from kitward.timeparse import format_instant, parse_instant

MAX_INSTALMENTS = 60
MAX_INTERVAL_DAYS = 366
# A caller-supplied schedule is bounded like other caller batches, and a
# single instalment may not exceed the largest storable integer.
MAX_SCHEDULE_ENTRIES = 1000
MAX_SCHEDULE_CENTS = 2**63 - 1


def require_instant(value: datetime, *, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(f"{field} must be an aware datetime", code="bad_time")
    if value.microsecond:
        # Stored instants are second-precision; truncating would move
        # the due instant silently.
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return value


def checked_count(value: int, *, field: str, minimum: int, maximum: int) -> int:
    # Checked by hand: require_int embeds the value in its message, and
    # formatting an integer with thousands of digits raises ValueError.
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValidationError(f"{field} must be a whole number in range", code="bad_int")
    return value


def plan_schedule(
    balance_cents: int,
    instalments: int,
    first_due: datetime,
    interval_days: int = 30,
) -> list[dict[str, Any]]:
    """Split a balance into dated instalments that sum back exactly.

    Remainder cents go to the earliest instalments, one each, so the
    schedule is deterministic: 100.00 over 3 instalments is 33.34,
    33.33, 33.33. Every instalment is at least one cent, so a plan may
    not have more instalments than the balance has cents.
    """
    if (
        isinstance(balance_cents, bool)
        or not isinstance(balance_cents, int)
        or not 1 <= balance_cents <= MAX_SCHEDULE_CENTS
    ):
        raise ValidationError("balance_cents must be positive integer cents", code="bad_money")
    instalments = checked_count(
        instalments, field="instalments", minimum=1, maximum=MAX_INSTALMENTS
    )
    interval_days = checked_count(
        interval_days, field="interval_days", minimum=1, maximum=MAX_INTERVAL_DAYS
    )
    first_due = require_instant(first_due, field="first_due")
    if instalments > balance_cents:
        raise ValidationError(
            f"{instalments} instalments cannot split {format_money(balance_cents)} "
            "into instalments of at least 0.01",
            code="bad_plan",
        )
    schedule: list[dict[str, Any]] = []
    cumulative = 0
    for index, amount in enumerate(split_evenly(balance_cents, instalments)):
        cumulative += amount
        try:
            due = first_due + timedelta(days=interval_days * index)
        except OverflowError as exc:
            raise ValidationError(
                "the schedule runs past the last representable date", code="bad_time"
            ) from exc
        schedule.append(
            {
                "number": index + 1,
                "due_at": format_instant(due),
                "amount_cents": amount,
                "cumulative_cents": cumulative,
            }
        )
    return schedule


def checked_schedule(schedule: list[dict[str, Any]]) -> list[tuple[datetime, int]]:
    """Validate a caller-supplied schedule into (due, amount) pairs."""
    if not isinstance(schedule, list) or not schedule:
        raise ValidationError("schedule must be a non-empty list of instalments", code="bad_plan")
    if len(schedule) > MAX_SCHEDULE_ENTRIES:
        raise ValidationError(
            f"schedule may hold at most {MAX_SCHEDULE_ENTRIES} instalments", code="bad_plan"
        )
    checked: list[tuple[datetime, int]] = []
    previous_due: datetime | None = None
    for entry in schedule:
        if not isinstance(entry, dict):
            raise ValidationError("schedule entries must be mappings", code="bad_plan")
        raw_amount = entry.get("amount_cents")
        if (
            isinstance(raw_amount, bool)
            or not isinstance(raw_amount, int)
            or not 1 <= raw_amount <= MAX_SCHEDULE_CENTS
        ):
            raise ValidationError("amount_cents must be positive integer cents", code="bad_money")
        amount = raw_amount
        raw_due = entry.get("due_at")
        if isinstance(raw_due, datetime):
            due = require_instant(raw_due, field="due_at")
        elif isinstance(raw_due, str):
            if "." in raw_due:
                # parse_instant truncates fractional seconds; refuse
                # rather than move the due instant silently.
                raise ValidationError("due_at must not carry fractional seconds", code="bad_time")
            due = parse_instant(raw_due, field="due_at")
        else:
            raise ValidationError("due_at must be an instant", code="bad_time")
        if previous_due is not None and due <= previous_due:
            raise ValidationError("schedule due dates must be strictly increasing", code="bad_plan")
        previous_due = due
        checked.append((due, amount))
    return checked
