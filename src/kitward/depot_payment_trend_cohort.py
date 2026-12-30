"""Depot payment trend cohort loading: monthly shares per depot."""

from __future__ import annotations

from typing import Any

from kitward.asset_payment_trend import _SUM_KEYS, _add_share, _blank_month, _signed
from kitward.scoped_trend_support import (
    add_method_total,
    aggregate_setup,
    blank_month_cells,
    finish_seen_counts,
    month_seen_sets,
    settlement_reservation_lines,
    settlement_rows,
    settlement_walk,
    split_parts,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly shares, plus reconciliation figures.

    Two set-based queries (settlements, their rentals' lines ordered
    depot then asset code); shares outside the category scope and
    unattributed rows totalled beside. Method totals collect net cash
    shares per depot. A settlement counts once per depot it touches, so
    depot settlement counts are incidences; the window count is rows.
    """
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    methods: dict[str, dict[str, int]] = {}
    rentals_seen: dict[tuple[str, str], set[int]] = {}
    customers_seen: dict[tuple[str, str], set[int]] = {}
    depot_rentals: dict[str, set[int]] = {}
    depot_customers: dict[str, set[int]] = {}
    unattributed = blank_month_cells(blank, _blank_month)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    lines_by_reservation: dict[int, list[tuple[str, str]]] = settlement_reservation_lines(
        store, start_text, end_text, ("depot_code", "category_code")
    )
    settlements = settlement_rows(store, start_text, end_text)
    has_unattributed = False
    walk = settlement_walk(
        settlements,
        lines_by_reservation,
        window,
        window_rentals,
        signed=_signed,
        add_share=_add_share,
    )
    for row, month, column, amount, rental_id, lines in walk:
        if not lines:
            has_unattributed = True
            _add_share(unattributed[month], column, amount)
            if rental_id is not None:
                stray_rentals[month].add(int(rental_id))
            stray_customers[month].add(int(row["customer_id"]))
            continue
        touched: set[str] = set()
        for part, (depot_code, category_code) in split_parts(amount, lines):
            if category is not None and category_code != category:
                _add_share(outside, column, part)
                continue
            cell = monthly.setdefault((depot_code, month), _blank_month(blank[month]))
            _add_share(cell, column, part)
            # Same depot, second line: money adds, the settlement
            # incidence was already counted for this depot.
            if depot_code in touched and column in ("payments_cents", "refunds_cents"):
                cell["settlement_count"] -= 1
            touched.add(depot_code)
            rentals_seen.setdefault((depot_code, month), set()).add(int(rental_id))
            customers_seen.setdefault((depot_code, month), set()).add(int(row["customer_id"]))
            depot_rentals.setdefault(depot_code, set()).add(int(rental_id))
            depot_customers.setdefault(depot_code, set()).add(int(row["customer_id"]))
            scope_rentals_by_month[month].add(int(rental_id))
            add_method_total(methods, depot_code, row["method"], column, part)
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    return dict(
        monthly=monthly,
        methods=methods,
        depot_rentals=depot_rentals,
        depot_customers=depot_customers,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        has_unattributed=has_unattributed,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
