"""Input checks and row loading for delivery and collection jobs.

The diary rules themselves live in :mod:`kitward.deliveries`; this layer
only judges the caller's values before any of them run. Every check
refuses typed and never renders an absurd value: an integer with
thousands of digits, a broken ``tzinfo`` or a non-text note must surface
as a validation error, not a raw crash or a silent default.
"""

from __future__ import annotations

from datetime import date as calendar_date
from datetime import datetime, timedelta
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.store import UTC, Store
from kitward.timeparse import day_window as day_window
from kitward.timeparse import parse_date
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_optional_text as checked_optional_text

DELIVERY_KINDS = ("delivery", "collection")
DELIVERY_STATUSES = ("scheduled", "en_route", "done", "failed", "cancelled")

# Jobs still to happen. A rental may hold at most one active job per kind.
ACTIVE_STATUSES = ("scheduled", "en_route")

# Largest id SQLite can bind; anything beyond crashes raw on binding.
_MAX_ID = 2**63 - 1


def checked_id(value: int, *, field: str) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the value (int-to-text limits crash error formatting).
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_ID:
        raise ValidationError(f"{field} must be a positive whole number", code="bad_int")
    return value


def checked_fee(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError("fee_cents must be zero or positive cents", code="bad_money")
    return require_storable_cents(value, field="fee_cents")


def require_aware(moment: datetime, *, field: str) -> datetime:
    refusal = f"{field} must be an aware datetime with an explicit offset"
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise ValidationError(refusal, code="bad_time")
    try:
        offset = moment.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(refusal, code="bad_time") from exc
    if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(hours=24):
        # No offset is naive in effect, and a non-timedelta or day-wide
        # offset is broken; comparing or formatting either crashes raw
        # (or silently reads local time) instead of refusing typed.
        raise ValidationError(refusal, code="bad_time")
    try:
        moment.astimezone(UTC)
    except OverflowError as exc:
        # The UTC equivalent leaves the representable range, so the
        # instant could never be stored or compared safely.
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc
    if moment.microsecond:
        # Stored instants have second precision; truncating would move
        # the job silently, so fractional seconds are refused outright.
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return moment


def require_day(value: calendar_date | str, *, field: str = "date") -> calendar_date:
    """A calendar day, as a ``date`` or ``YYYY-MM-DD`` text; never a datetime."""
    if isinstance(value, str):
        return parse_date(value, field=field)
    if isinstance(value, datetime) or not isinstance(value, calendar_date):
        raise ValidationError(f"{field} must be a date like 2026-01-05", code="bad_date")
    return value


def delivery_row(store: Store, delivery_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT d.*, c.code AS customer_code FROM deliveries d "
        "JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id WHERE d.id = ?",
        (delivery_id,),
    )
    if row is None:
        raise NotFoundError(f"delivery {delivery_id} does not exist", code="not_found")
    return row
