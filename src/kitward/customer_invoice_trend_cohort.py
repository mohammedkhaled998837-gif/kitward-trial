"""Cohort loading for the customer invoice trend.

Movements before the return cohort by UTC return month and later
corrections by their own month, so a closed month never changes;
depot/category filters scope by the
rental's first line (depot then asset code), current register values,
with excluded invoices totalled beside scope as out-of-scope so
scope + out-of-scope equals every window invoice. Rentals still out
are counted beside totals.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS, _blank_month
from kitward.asset_invoice_trend_cohort import invoice_entries
from kitward.scoped_trend_support import (
    aggregate_setup,
    finish_seen_counts,
    invoice_reservation_lines,
)
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    depot: str | None,
    category: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-customer monthly invoices in scope, plus reconciliation."""
    start_text, end_text, segments = cohort
    blank, monthly, scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    rentals = invoice_entries(store, start_text, end_text, tax_percent)
    lines_by_reservation = invoice_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_code", "category_code")
    )
    first_line = {
        reservation_id: lines[0][1:] for reservation_id, lines in lines_by_reservation.items()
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
        whole = rental["whole"]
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
        for line in lines_by_reservation.get(int(rental["reservation_id"]), []):
            assets_seen.setdefault((customer_id, month), set()).add(int(line[0]))
        customer_rentals.setdefault(customer_id, set()).add(rental_id)
        scope_rentals_by_month[month].add(rental_id)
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
        window_invoice_count=sum(int(r["whole"]["invoice_count"]) for r in rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
