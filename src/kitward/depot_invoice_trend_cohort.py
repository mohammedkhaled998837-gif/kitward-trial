"""Cohort loading for the depot invoice trend report.

Per-depot monthly invoice shares plus the unattributed, out-of-scope
and whole-window reconciliation figures beside them; see
:mod:`kitward.depot_invoice_trend` for the attribution rules.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS, _blank_month
from kitward.asset_invoice_trend_cohort import (
    add_invoice,
    invoice_entries,
    invoice_shares,
)
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    finish_seen_counts,
    invoice_reservation_lines,
    month_seen_sets,
)
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    category: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-depot monthly invoice shares in scope, plus reconciliation."""
    start_text, end_text, segments = cohort
    blank, monthly, scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    rentals = invoice_entries(store, start_text, end_text, tax_percent)
    lines_by_reservation: dict[int, list[tuple[int, int, str]]] = invoice_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_id", "category_code")
    )
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    depot_rentals: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    unattributed = blank_month_cells(blank, _blank_month)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)

    add = add_invoice

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        whole = rental["whole"]
        add(window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(unattributed[month], whole)
            stray_rentals[month].add(rental_id)
            stray_customers[month].add(int(rental["customer_id"]))
            continue
        shares = invoice_shares(whole, len(lines))
        for (asset_id, depot_id, line_category), share in zip(lines, shares, strict=True):
            if category is not None and line_category != category:
                add(outside, share)
                continue
            cell = monthly.setdefault((depot_id, month), _blank_month(blank[month]))
            add(cell, share)
            rentals_seen.setdefault((depot_id, month), set()).add(rental_id)
            customers_seen.setdefault((depot_id, month), set()).add(int(rental["customer_id"]))
            assets_seen.setdefault((depot_id, month), set()).add(asset_id)
            depot_rentals.setdefault(depot_id, set()).add(rental_id)
            depot_assets.setdefault(depot_id, set()).add(asset_id)
            scope_rentals_by_month[month].add(rental_id)
    finish_seen_counts(
        monthly,
        {
            "rental_count": rentals_seen,
            "customer_count": customers_seen,
            "asset_count": assets_seen,
        },
    )
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    for cell in unattributed.values():
        cell["asset_count"] = 0
    still_out = store.fetch_one(
        "SELECT COUNT(*) AS n FROM rentals WHERE status = 'out' AND checked_out_at < ?",
        (end_text,),
    )
    return dict(
        monthly=monthly,
        depot_rentals=depot_rentals,
        depot_assets=depot_assets,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_invoice_count=sum(int(r["whole"]["invoice_count"]) for r in rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
