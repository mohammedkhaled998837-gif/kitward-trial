"""Support layer for damage claims.

The status vocabulary, boundary checks for ids and amounts, claim row
loading, and the transition guard live here; opening, assessing,
approving, rejecting, settling, and reading claims stay in
:mod:`kitward.claims`.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.store import Store

CLAIM_STATUSES = ("open", "assessed", "approved", "settled", "rejected")

# Claims still being worked; a rental/asset pair may hold at most one.
ACTIVE_STATUSES = ("open", "assessed")

# Largest id SQLite can bind; anything beyond crashes raw on binding.
MAX_ID = 2**63 - 1


def checked_id(value: int, *, field: str) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the value (int-to-text limits crash error formatting).
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_ID:
        raise ValidationError(f"{field} must be a positive whole number", code="bad_int")
    return value


def checked_cents(value: int, *, field: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValidationError(f"{field} must be at least {minimum} cents", code="bad_money")
    return require_storable_cents(value, field=field)


CLAIM_SELECT = (
    "SELECT cl.*, a.code AS asset_code, c.code AS customer_code FROM claims cl "
    "JOIN assets a ON a.id = cl.asset_id "
    "JOIN rentals rt ON rt.id = cl.rental_id "
    "JOIN reservations r ON r.id = rt.reservation_id "
    "JOIN customers c ON c.id = r.customer_id "
)


def claim_row(store: Store, claim_id: int) -> dict[str, Any]:
    row = store.fetch_one(CLAIM_SELECT + "WHERE cl.id = ?", (claim_id,))
    if row is None:
        raise NotFoundError(f"claim {claim_id} does not exist", code="not_found")
    return row


def transition(
    store: Store, claim_id: int, *, allowed: tuple[str, ...], verb: str
) -> dict[str, Any]:
    """Fetch a claim inside the caller's transaction, or refuse the move."""
    claim = claim_row(store, claim_id)
    if claim["status"] not in allowed:
        raise StateError(
            f"claim {claim_id} is {claim['status']} and cannot be {verb}; "
            f"only a {' or '.join(allowed)} claim can",
            code="bad_transition",
        )
    return claim
