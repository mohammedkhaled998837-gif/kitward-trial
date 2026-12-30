"""Input checks and row loading for delivery and collection jobs.

The diary rules themselves live in :mod:`kitward.deliveries`; this layer
only judges the caller's values before any of them run. Every check
refuses typed and never renders an absurd value: an integer with
thousands of digits, a broken ``tzinfo`` or a non-text note must surface
as a validation error, not a raw crash or a silent default.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import require_storable_cents
from kitward.store import Store, row_or_refuse
from kitward.timeparse import day_window as day_window
from kitward.timeparse import require_day as require_day
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_id as _checked_id
from kitward.validation import checked_optional_text as checked_optional_text
from kitward.validation import require_aware as require_aware

DELIVERY_KINDS = ("delivery", "collection")
DELIVERY_STATUSES = ("scheduled", "en_route", "done", "failed", "cancelled")

# Jobs still to happen. A rental may hold at most one active job per kind.
ACTIVE_STATUSES = ("scheduled", "en_route")

# Largest id SQLite can bind; anything beyond crashes raw on binding.


def checked_id(value: int, *, field: str) -> int:
    return _checked_id(value, field=field, wording="must be a positive whole number")


def checked_fee(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValidationError("fee_cents must be zero or positive cents", code="bad_money")
    return require_storable_cents(value, field="fee_cents")


def delivery_row(store: Store, delivery_id: int) -> dict[str, Any]:
    return row_or_refuse(
        store,
        "SELECT d.*, c.code AS customer_code FROM deliveries d "
        "JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id WHERE d.id = ?",
        (delivery_id,),
        f"delivery {delivery_id} does not exist",
    )
