"""Boundary checks and row reading for rentals.

Checkout, return and listing live in :mod:`kitward.rentals`; the typed
argument checks and the reservation read they share live here so each
operation validates its inputs exactly one way.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.store import Store, row_or_refuse
from kitward.validation import checked_id as _checked_id
from kitward.validation import require_aware as _require_aware

LATE_GRACE = timedelta(hours=2)
RENTAL_STATUSES = ("out", "returned")

# SQLite integers are signed 64-bit; anything larger cannot be stored or
# even bound as a query parameter, so refuse it typed instead of crashing.


def checked_id(value: int, *, field: str) -> int:
    return _checked_id(value, field=field, wording="must be a whole number in the stored range")


def checked_nonnegative_cents(value: int, *, field: str) -> int:
    # The storable cap runs first: it refuses absurd magnitudes without
    # rendering them, so the minimum check only ever formats bounded
    # amounts.
    return require_cents(require_storable_cents(value, field=field), field=field, minimum=0)


def require_aware(moment: datetime, *, field: str) -> datetime:
    return _require_aware(
        moment,
        field=field,
        fractional_message=f"{field} must be a whole second, without fractional seconds",
    )


def reservation_row(store: Store, reservation_id: int) -> dict[str, Any]:
    return row_or_refuse(
        store,
        "SELECT r.*, c.code AS customer_code, c.blocked AS customer_blocked, "
        "c.credit_limit_cents AS credit_limit_cents "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
        f"reservation {reservation_id} does not exist",
    )
