"""Customer loyalty tiers from rental history.

Tier definitions live with the caller, like rate cards and seasonal
calendars: nothing in the database records which tiers were in force
when, so every call takes the definition mapping and the report is a
pure function of that mapping plus the rental history. The shape is::

    {"tiers": [{"name": "silver", "min_rentals": 3,
                "min_spend_cents": 100000},
               {"name": "gold", "min_rentals": 10,
                "min_spend_cents": 500000}]}

A customer qualifies for a tier only when **both** thresholds are met:
completed rentals (checked out and returned at or before ``as_of``)
and lifetime spend. Spend is the net of every charge kind recorded at
or before ``as_of`` on the customer's rentals, so a damage credit
reduces spend exactly as it reduces the balance; deposit custody is
never spend and payments are settlement, not spend, so neither counts.
Rentals still out count in ``rentals_out`` but earn no tier credit
until they come back, and charges recorded after ``as_of`` are
invisible, so re-running the report for a past instant reproduces
that instant's tiers.

Tiers must form a ladder: sorted by threshold, each tier must demand
at least as much as the one below on both axes and strictly more on
at least one, otherwise "highest tier qualified for" would depend on
list order. A customer meeting no tier is ``untiered`` (``tier`` is
``None``), never silently placed in the lowest tier.

Upgrade candidates are customers below the top tier whose progress
toward the next tier reaches ``upgrade_threshold_percent``. Progress
is the weaker of the two threshold ratios (rentals done over rentals
required, spend over spend required, each capped at 100), because
both thresholds must be met: a customer at 200% of the spend
threshold and 50% of the rental threshold is halfway there, not
there. The report is read-only; applying a tier (a discount, a credit
limit) stays the caller's decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward import markers
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_tiers_definitions import percent as _percent
from kitward.customer_tiers_definitions import validate_tiers
from kitward.errors import NotFoundError
from kitward.reports import Instant
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code, require_int

__all__ = [
    "customer_tier",
    "tier_report",
    "tier_rows",
    "validate_tiers",
]


def _history(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Per-customer rental history at an instant, one set-based query."""
    return store.fetch_all(
        "SELECT c.code AS customer_code, c.name AS name, c.blocked AS blocked, "
        "COUNT(DISTINCT CASE WHEN r.returned_at IS NOT NULL AND r.returned_at <= ? "
        "THEN r.id END) AS completed_rentals, "
        "COUNT(DISTINCT CASE WHEN r.checked_out_at <= ? "
        "AND (r.returned_at IS NULL OR r.returned_at > ?) THEN r.id END) AS rentals_out, "
        "COALESCE(SUM(CASE WHEN ch.created_at <= ? THEN ch.amount_cents END), 0) "
        "AS spend_cents, "
        "MIN(r.checked_out_at) AS first_rental_at, "
        "MAX(CASE WHEN r.returned_at <= ? THEN r.returned_at END) AS last_returned_at "
        "FROM customers c "
        "LEFT JOIN reservations res ON res.customer_id = c.id "
        "LEFT JOIN rentals r ON r.reservation_id = res.id AND r.checked_out_at <= ? "
        "LEFT JOIN charges ch ON ch.rental_id = r.id "
        "GROUP BY c.id ORDER BY c.code",
        (as_of_text, as_of_text, as_of_text, as_of_text, as_of_text, as_of_text),
    )


def _placed(
    history: dict[str, Any], ladder: list[dict[str, Any]], upgrade_threshold_percent: int
) -> dict[str, Any]:
    completed = int(history["completed_rentals"])
    spend = int(history["spend_cents"])
    qualified = [
        tier
        for tier in ladder
        if completed >= tier["min_rentals"] and spend >= tier["min_spend_cents"]
    ]
    current = qualified[-1] if qualified else None
    current_index = ladder.index(current) if current is not None else -1
    next_tier = ladder[current_index + 1] if current_index + 1 < len(ladder) else None
    progress: float | None = None
    rentals_needed: int | None = None
    spend_needed: int | None = None
    if next_tier is not None:
        progress = min(
            _percent(completed, int(next_tier["min_rentals"])),
            _percent(spend, int(next_tier["min_spend_cents"])),
        )
        rentals_needed = max(0, int(next_tier["min_rentals"]) - completed)
        spend_needed = max(0, int(next_tier["min_spend_cents"]) - spend)
    return {
        "customer_code": str(history["customer_code"]),
        "name": str(history["name"]),
        "blocked": bool(history["blocked"]),
        "completed_rentals": completed,
        "rentals_out": int(history["rentals_out"]),
        "spend_cents": spend,
        "first_rental_at": history["first_rental_at"],
        "last_returned_at": history["last_returned_at"],
        "tier": current["name"] if current is not None else None,
        "next_tier": next_tier["name"] if next_tier is not None else None,
        "rentals_needed": rentals_needed,
        "spend_needed_cents": spend_needed,
        "progress_percent": progress,
        "upgrade_candidate": progress is not None and progress >= upgrade_threshold_percent,
    }


def tier_report(
    store: Store,
    tiers: Mapping[str, Any],
    *,
    as_of: Instant | None = None,
    upgrade_threshold_percent: int = 80,
) -> dict[str, Any]:
    """Read-only loyalty placement for every customer.

    Every registered customer appears, including blocked customers and
    customers with no rentals at all (untiered, zero figures), in code
    order. ``tiers`` rolls the placements up per tier lowest first,
    each with its customer codes and exact rental/spend totals;
    ``untiered`` does the same for customers meeting no tier, so tier
    counts plus untiered always sum to the customer count.
    ``upgrade_candidates`` lists customers at or past
    ``upgrade_threshold_percent`` progress toward their next tier,
    closest first (progress descending, then code), with exactly what
    each still needs.
    """
    threshold = require_int(
        upgrade_threshold_percent,
        field="upgrade_threshold_percent",
        minimum=1,
        maximum=100,
    )
    ladder = validate_tiers(tiers)["tiers"]
    # stored_moment, not the reports helper: fractional seconds and a
    # broken tzinfo refuse typed instead of truncating or crashing.
    as_of_text = format_instant(markers.stored_moment(as_of, field="as_of"))
    customers = [_placed(row, ladder, threshold) for row in _history(store, as_of_text)]
    tier_rows: list[dict[str, Any]] = []
    for tier in ladder:
        members = [row for row in customers if row["tier"] == tier["name"]]
        tier_rows.append(
            {
                "name": tier["name"],
                "min_rentals": tier["min_rentals"],
                "min_spend_cents": tier["min_spend_cents"],
                "customer_count": len(members),
                "customer_codes": [row["customer_code"] for row in members],
                "completed_rentals": sum(int(row["completed_rentals"]) for row in members),
                "spend_cents": sum(int(row["spend_cents"]) for row in members),
            }
        )
    untiered = [row for row in customers if row["tier"] is None]
    candidates = sorted(
        (row for row in customers if row["upgrade_candidate"]),
        key=lambda row: (-float(row["progress_percent"]), str(row["customer_code"])),
    )
    return {
        "as_of": as_of_text,
        "upgrade_threshold_percent": threshold,
        "customers": customers,
        "tiers": tier_rows,
        "untiered": {
            "customer_count": len(untiered),
            "customer_codes": [row["customer_code"] for row in untiered],
            "completed_rentals": sum(int(row["completed_rentals"]) for row in untiered),
            "spend_cents": sum(int(row["spend_cents"]) for row in untiered),
        },
        "upgrade_candidates": [
            {
                "customer_code": row["customer_code"],
                "tier": row["tier"],
                "next_tier": row["next_tier"],
                "progress_percent": row["progress_percent"],
                "rentals_needed": row["rentals_needed"],
                "spend_needed_cents": row["spend_needed_cents"],
            }
            for row in candidates
        ],
        "totals": {
            "customer_count": len(customers),
            "tiered_count": len(customers) - len(untiered),
            "untiered_count": len(untiered),
            "completed_rentals": sum(int(row["completed_rentals"]) for row in customers),
            "rentals_out": sum(int(row["rentals_out"]) for row in customers),
            "spend_cents": sum(int(row["spend_cents"]) for row in customers),
            "upgrade_candidate_count": len(candidates),
        },
    }


def customer_tier(
    store: Store,
    tiers: Mapping[str, Any],
    customer_code: str,
    *,
    as_of: Instant | None = None,
    upgrade_threshold_percent: int = 80,
) -> dict[str, Any]:
    """One customer's tier placement; unknown customers are refused.

    A mistyped code must not read as an untiered customer with no
    history, so it is ``customer_not_found`` rather than an empty
    placement.
    """
    code = require_code(customer_code, field="customer code")
    report = tier_report(
        store, tiers, as_of=as_of, upgrade_threshold_percent=upgrade_threshold_percent
    )
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


tier_rows = _customer_rows_fn(
    "tier",
    "tier_report",
    "customer_code name blocked completed_rentals rentals_out spend_cents tier "
    "next_tier rentals_needed spend_needed_cents progress_percent upgrade_candidate",
)
