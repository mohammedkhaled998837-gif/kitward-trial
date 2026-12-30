"""Cohort loading for the customer invoice trend.

Rentals cohort by UTC return month, valued exactly as
``build_invoice`` would today; depot/category filters scope by the
rental's first line (depot then asset code), current register values,
with excluded invoices totalled beside scope as out-of-scope so
scope + out-of-scope equals every window invoice. Rentals still out
are counted beside totals.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS, _blank_month, _invoice_figures
from kitward.scoped_trend_support import (
    aggregate_setup,
    finish_seen_counts,
    returned_rentals,
    returned_reservation_lines,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-customer monthly invoices in scope, plus reconciliation."""
    blank, monthly, scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    rentals = returned_rentals(store, start_text, end_text)
    figures = _invoice_figures(store, start_text, end_text, tax_percent)
    first_line = {
        reservation_id: lines[0]
        for reservation_id, lines in returned_reservation_lines(
            store, start_text, end_text, ("depot_code", "category_code")
        ).items()
    }
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)

    def add(target: dict[str, Any], values: Mapping[str, int]) -> None:
        for key in _SUM_KEYS:
            target[key] += values[key]

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        customer_id = int(rental["customer_id"])
        held = int(rental["deposit_held_cents"])
        whole = dict(figures.get(rental_id, dict.fromkeys(_SUM_KEYS, 0)))
        whole["deposit_held_cents"] = held
        whole["deposit_remaining_cents"] = held - whole["deposit_refunded_cents"]
        whole["invoice_count"] = 1
        add(window, whole)
        home = first_line.get(int(rental["reservation_id"]))
        if (depot is not None and (home is None or home[0] != depot)) or (
            category is not None and (home is None or home[1] != category)
        ):
            add(outside, whole)
            continue
        cell = monthly.setdefault((customer_id, month), _blank_month(blank[month]))
        add(cell, whole)
        rentals_seen.setdefault((customer_id, month), set()).add(rental_id)
        customer_rentals.setdefault(customer_id, set()).add(rental_id)
        scope_rentals_by_month[month].add(rental_id)
    for row in store.fetch_all(
        """
        SELECT rv.customer_id, substr(rt.returned_at, 1, 7) AS month, rl.asset_id
        FROM rentals rt JOIN reservations rv ON rv.id = rt.reservation_id
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        WHERE rt.status = 'returned' AND rt.returned_at >= ? AND rt.returned_at < ?
        """,
        (start_text, end_text),
    ):
        key = (int(row["customer_id"]), str(row["month"]))
        if key in monthly:
            assets_seen.setdefault(key, set()).add(int(row["asset_id"]))
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": assets_seen})
    still_out = store.fetch_one(
        "SELECT COUNT(*) AS n FROM rentals WHERE status = 'out' AND checked_out_at < ?",
        (end_text,),
    )
    return dict(
        monthly=monthly,
        customer_rentals=customer_rentals,
        scope_rentals_by_month=scope_rentals_by_month,
        outside=outside,
        window=window,
        window_invoice_count=len(rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
