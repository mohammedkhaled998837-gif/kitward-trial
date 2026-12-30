"""Customer charge trend cohort: monthly charge loading and scope.

The loading layer behind ``customer_charge_trend``: blank month cells,
exact-cent charge accumulation into a cell, and the two set-based
queries that attribute every charge in the window whole to its
customer and month, with depot/category scope decided by the rental's
first line and out-of-scope charges reconciled beside the scope.
"""

from __future__ import annotations

from typing import Any

from kitward.scoped_trend_support import (
    aggregate_setup,
    charge_reservation_lines,
    charge_rows,
    finish_seen_counts,
    scoped_blank_month_fn,
)
from kitward.store import Store

KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
CORE, FRICTION = ("rental", "delivery"), ("late", "damage", "cleaning")
SUM_KEYS = (
    "gross_cents",
    "credits_cents",
    "net_cents",
    "core_cents",
    "friction_cents",
    "other_cents",
    "charge_count",
    "positive_charge_count",
    "credit_charge_count",
    "zero_charge_count",
)


blank_month = scoped_blank_month_fn(SUM_KEYS, ("rental_count", "asset_count"), kind_keys=KINDS)


def add_charge(cell: dict[str, Any], kind: str, amount: int) -> None:
    """One charge into a month or reconciliation bucket, exact cents."""
    if amount > 0:
        cell["gross_cents"] += amount
        cell["positive_charge_count"] += 1
    elif amount < 0:
        cell["credits_cents"] += -amount
        cell["credit_charge_count"] += 1
    else:
        cell["zero_charge_count"] += 1
    cell["net_cents"] += amount
    cell["charge_count"] += 1
    cell[f"{kind}_cents"] += amount
    cell[f"{kind}_charge_count"] += 1
    # "other" is its own group: other_cents already took the amount above.
    if kind in CORE:
        cell["core_cents"] += amount
    elif kind in FRICTION:
        cell["friction_cents"] += amount


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
) -> dict[str, Any]:
    """Per-customer monthly charges in scope, plus reconciliation.

    Two set-based queries; the rental's first line decides scope.
    """
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    customer_assets: dict[int, set[int]] = {}  # distinct rentals/assets per customer
    largest: dict[int, int] = {}
    largest_credit: dict[int, int] = {}
    outside, window = blank_month(segments[0]), blank_month(segments[0])
    lines_by_reservation: dict[int, list[tuple[int, str, str]]] = charge_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_code", "category_code")
    )
    charges = charge_rows(store, start_text, end_text)
    for row in charges:
        month, kind, amount = str(row["month"]), str(row["kind"]), int(row["amount_cents"])
        rental_id = int(row["rental_id"])
        window_rentals.add(rental_id)
        add_charge(window, kind, amount)
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        in_scope = (depot is None or (bool(lines) and lines[0][1] == depot)) and (
            category is None or (bool(lines) and lines[0][2] == category)
        )
        if not in_scope:
            add_charge(outside, kind, amount)
            continue
        customer_id = int(row["customer_id"])
        cell = monthly.setdefault((customer_id, month), blank_month(blank[month]))
        add_charge(cell, kind, amount)
        rentals_seen.setdefault((customer_id, month), set()).add(rental_id)
        customer_rentals.setdefault(customer_id, set()).add(rental_id)
        scope_rentals_by_month[month].add(rental_id)
        asset_ids = {asset_id for asset_id, _, _ in lines}
        assets_seen.setdefault((customer_id, month), set()).update(asset_ids)
        customer_assets.setdefault(customer_id, set()).update(asset_ids)
        if amount > 0:
            largest[customer_id] = max(amount, largest.get(customer_id, 0))
        elif amount < 0:
            largest_credit[customer_id] = max(-amount, largest_credit.get(customer_id, 0))
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "asset_count": assets_seen})
    return dict(
        monthly=monthly,
        customer_rentals=customer_rentals,
        customer_assets=customer_assets,
        scope_rentals_by_month=scope_rentals_by_month,
        largest=largest,
        largest_credit=largest_credit,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
