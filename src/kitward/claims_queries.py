"""Read queries for damage claims.

Single-claim lookup, filtered listing, and the by-status summary live
here; the lifecycle transitions stay in :mod:`kitward.claims`, which
re-exports these reads.
"""

from __future__ import annotations

from typing import Any

from kitward.claims_support import CLAIM_SELECT, CLAIM_STATUSES, checked_id, claim_row
from kitward.store import Store
from kitward.validation import require_choice


def get_claim(store: Store, claim_id: int) -> dict[str, Any]:
    """One claim with its asset and customer codes, or ``not_found``."""
    claim_id = checked_id(claim_id, field="claim_id")
    return claim_row(store, claim_id)


def list_claims(
    store: Store,
    rental_id: int | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """Claims in opening order, optionally filtered.

    Filtering by a rental that does not exist simply matches nothing.
    """
    if rental_id is not None:
        rental_id = checked_id(rental_id, field="rental_id")
    if status is not None:
        status = require_choice(status, CLAIM_STATUSES, field="status")
    return store.fetch_all(
        CLAIM_SELECT + "WHERE (? IS NULL OR cl.rental_id = ?) AND (? IS NULL OR cl.status = ?) "
        "ORDER BY cl.id",
        (rental_id, rental_id, status, status),
    )


def claim_summary(store: Store) -> dict[str, Any]:
    """Counts and amounts by status, zero-filled for quiet statuses.

    ``assessed_cents`` sums only claims that have been assessed, and
    ``settled_cents`` is the assessed total of settled claims: the money
    actually credited back to rentals so far.
    """
    grouped = store.fetch_all(
        "SELECT status, COUNT(*) AS claims, "
        "COALESCE(SUM(claimed_cents), 0) AS claimed, "
        "COALESCE(SUM(assessed_cents), 0) AS assessed "
        "FROM claims GROUP BY status"
    )
    by_status = {
        status: {"count": 0, "claimed_cents": 0, "assessed_cents": 0} for status in CLAIM_STATUSES
    }
    for row in grouped:
        by_status[str(row["status"])] = {
            "count": int(row["claims"]),
            "claimed_cents": int(row["claimed"]),
            "assessed_cents": int(row["assessed"]),
        }
    return {
        "by_status": by_status,
        "total_count": sum(entry["count"] for entry in by_status.values()),
        "total_claimed_cents": sum(entry["claimed_cents"] for entry in by_status.values()),
        "total_assessed_cents": sum(entry["assessed_cents"] for entry in by_status.values()),
        "settled_cents": by_status["settled"]["assessed_cents"],
    }
