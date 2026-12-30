"""Boundary checks and row reading for rentals.

Checkout, return and listing live in :mod:`kitward.rentals`; the typed
argument checks and the reservation read they share live here so each
operation validates its inputs exactly one way.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.store import Store

LATE_GRACE = timedelta(hours=2)
RENTAL_STATUSES = ("out", "returned")

# SQLite integers are signed 64-bit; anything larger cannot be stored or
# even bound as a query parameter, so refuse it typed instead of crashing.
MAX_STORED_INT = 2**63 - 1


def checked_id(value: int, *, field: str) -> int:
    # Hand-checked so an absurd digit count is refused typed instead of
    # crashing while the shared validator formats it into its message.
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_STORED_INT:
        raise ValidationError(f"{field} must be a whole number in the stored range", code="bad_int")
    return value


def checked_nonnegative_cents(value: int, *, field: str) -> int:
    # The storable cap runs first: it refuses absurd magnitudes without
    # rendering them, so the minimum check only ever formats bounded
    # amounts.
    return require_cents(require_storable_cents(value, field=field), field=field, minimum=0)


def require_aware(moment: datetime, *, field: str) -> datetime:
    # A tzinfo whose utcoffset() returns None is naive in effect:
    # comparing it with stored UTC instants crashes raw, and formatting
    # it would silently read the wall time in the host's local zone.
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise ValidationError(
            f"{field} must be an aware datetime with an explicit offset", code="bad_time"
        )
    try:
        offset = moment.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(
            f"{field} must be an aware datetime with an explicit offset", code="bad_time"
        ) from exc
    if offset is None or not -timedelta(hours=24) < offset < timedelta(hours=24):
        raise ValidationError(
            f"{field} must be an aware datetime with an explicit offset", code="bad_time"
        )
    try:
        moment.astimezone(timezone.utc)
    except OverflowError as exc:
        # The UTC equivalent leaves the representable range, so the
        # instant could never be stored or compared safely.
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc
    if moment.microsecond:
        # Stored instants have second precision; accepting a fractional
        # instant would price or compare time that is never recorded.
        raise ValidationError(
            f"{field} must be a whole second, without fractional seconds", code="bad_time"
        )
    return moment


def reservation_row(store: Store, reservation_id: int) -> dict[str, Any]:
    row = store.fetch_one(
        "SELECT r.*, c.code AS customer_code, c.blocked AS customer_blocked, "
        "c.credit_limit_cents AS credit_limit_cents "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
    )
    if row is None:
        raise NotFoundError(f"reservation {reservation_id} does not exist", code="not_found")
    return row
