"""Depot tax trend cohort loading: per-depot monthly tax sums in
scope, plus reconciliation.

Two set-based queries (charges, their lines ordered depot then
asset code). Shares accumulate into asset-month cells first --
the flooring grain -- then finalised cells sum into their home
depot, out-of-scope, or (line-less) unattributed, so the three
parts sum to the window exactly whatever the filter.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _add_share, _finalise
from kitward.scoped_trend_support import (
    blank_month_cells,
    charge_reservation_lines,
    charge_rows,
    finish_seen_counts,
    month_seen_sets,
    scoped_blank_month_fn,
    segments_by_month,
    split_parts,
)
from kitward.store import Store

blank_month = scoped_blank_month_fn(_SUM_KEYS, ("rental_count", "customer_count", "asset_count"))


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    category: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    blank = segments_by_month(segments)
    lines_by_reservation: dict[int, list[tuple[int, int, str]]] = charge_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_id", "category_code")
    )
    # Asset-month cells keyed with their depot and scope; the meta
    # travels beside so finalised cells land in the right bucket.
    cells: dict[tuple[int, str], dict[str, Any]] = {}
    cell_home: dict[tuple[int, str], tuple[int, bool]] = {}
    stray_cells: dict[tuple[int, str], dict[str, Any]] = {}
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
    depot_rentals: dict[int, set[int]] = {}
    depot_assets: dict[int, set[int]] = {}
    month_rentals: dict[tuple[int, str], set[int]] = {}
    month_customers: dict[tuple[int, str], set[int]] = {}
    month_assets: dict[tuple[int, str], set[int]] = {}
    scope_rentals_by_month = month_seen_sets(blank)
    scope_assets_by_month = month_seen_sets(blank)
    scope_customers_by_month = month_seen_sets(blank)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    window = dict.fromkeys(_SUM_KEYS, 0)
    window_rentals: set[int] = set()
    window_charge_count = 0
    for charge in charge_rows(store, start_text, end_text):
        window_charge_count += 1
        rental_id, month = int(charge["rental_id"]), str(charge["month"])
        kind, amount = str(charge["kind"]), int(charge["amount_cents"])
        customer_id = int(charge["customer_id"])
        window_rentals.add(rental_id)
        _add_share(window, kind, amount)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            cell = stray_cells.setdefault((rental_id, month), blank_month(blank[month]))
            _add_share(cell, kind, amount)
            stray_rentals[month].add(rental_id)
            stray_customers[month].add(customer_id)
            continue
        for part, (asset_id, depot_id, line_category) in split_parts(amount, lines):
            in_scope = category is None or line_category == category
            cell_key = (asset_id, month)
            cell = cells.setdefault(cell_key, blank_month(blank[month]))
            cell_home[cell_key] = (depot_id, in_scope)
            _add_share(cell, kind, part)
            if not in_scope:
                continue
            depot_rentals.setdefault(depot_id, set()).add(rental_id)
            depot_assets.setdefault(depot_id, set()).add(asset_id)
            month_rentals.setdefault((depot_id, month), set()).add(rental_id)
            month_customers.setdefault((depot_id, month), set()).add(customer_id)
            month_assets.setdefault((depot_id, month), set()).add(asset_id)
            scope_rentals_by_month[month].add(rental_id)
            scope_assets_by_month[month].add(asset_id)
            scope_customers_by_month[month].add(customer_id)
            kinds.setdefault(depot_id, dict.fromkeys(_KINDS, 0))[kind] += part
            kind_counts.setdefault(depot_id, dict.fromkeys(_KINDS, 0))[kind] += 1
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    floored: dict[int, int] = {}
    outside = dict.fromkeys(_SUM_KEYS, 0)
    for (asset_id, month), cell in cells.items():
        _finalise(cell, tax_percent)
        depot_id, in_scope = cell_home[(asset_id, month)]
        if not in_scope:
            for key in _SUM_KEYS:
                outside[key] += int(cell[key])
            continue
        if int(cell["net_taxable_cents"]) < 0:
            floored[depot_id] = floored.get(depot_id, 0) + 1
        bucket = monthly.setdefault((depot_id, month), blank_month(blank[month]))
        for key in _SUM_KEYS:
            bucket[key] += int(cell[key])
    finish_seen_counts(
        monthly,
        {
            "rental_count": month_rentals,
            "customer_count": month_customers,
            "asset_count": month_assets,
        },
    )
    unattributed = blank_month_cells(blank, blank_month)
    for (_rental_id, month), cell in stray_cells.items():
        _finalise(cell, tax_percent)
        for key in _SUM_KEYS:
            unattributed[month][key] += int(cell[key])
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    # Window base and tax are sums of the floored, rounded cells,
    # never a fresh floor of the window net.
    for key in ("taxable_base_cents", "tax_cents"):
        window[key] = (
            sum(int(cell[key]) for cell in monthly.values())
            + sum(int(cell[key]) for cell in unattributed.values())
            + outside[key]
        )
    window["total_with_tax_cents"] = window["charges_total_cents"] + window["tax_cents"]
    return dict(
        monthly=monthly,
        kinds=kinds,
        kind_counts=kind_counts,
        depot_rentals=depot_rentals,
        depot_assets=depot_assets,
        floored=floored,
        scope_rentals_by_month=scope_rentals_by_month,
        scope_assets_by_month=scope_assets_by_month,
        scope_customers_by_month=scope_customers_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_charge_count=window_charge_count,
        window_rental_count=len(window_rentals),
    )
