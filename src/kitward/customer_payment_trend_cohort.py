"""Customer payment trend cohort loading: monthly settlements per customer."""

from __future__ import annotations

from typing import Any

from kitward.asset_payment_trend import _SUM_KEYS, _add_share, _signed
from kitward.scoped_trend_support import (
    add_method_total,
    aggregate_setup,
    finish_seen_counts,
    scoped_blank_month_fn,
    settlement_reservation_lines,
    settlement_rows,
    settlement_walk,
)
from kitward.store import Store

blank_month = scoped_blank_month_fn(_SUM_KEYS, ("rental_count", "asset_count"))


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    category: str | None,
) -> dict[str, Any]:
    """Per-customer monthly settlements in scope, plus reconciliation.

    Two set-based queries (settlements, their rentals' lines ordered
    depot then asset code); the first line decides depot/category
    scope, and rows outside it total beside. Method totals collect
    net cash in scope.
    """
    blank, monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    methods: dict[int, dict[str, int]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    lines_by_reservation: dict[int, list[tuple[int, str, str]]] = settlement_reservation_lines(
        store, start_text, end_text, ("asset_id", "depot_code", "category_code")
    )
    settlements = settlement_rows(store, start_text, end_text)
    walk = settlement_walk(
        settlements,
        lines_by_reservation,
        window,
        window_rentals,
        signed=_signed,
        add_share=_add_share,
    )
    for row, month, column, amount, rental_id, lines in walk:
        in_scope = (depot is None or (bool(lines) and lines[0][1] == depot)) and (
            category is None or (bool(lines) and lines[0][2] == category)
        )
        if not in_scope:
            _add_share(outside, column, amount)
            continue
        customer_id = int(row["customer_id"])
        cell = monthly.setdefault((customer_id, month), blank_month(blank[month]))
        _add_share(cell, column, amount)
        if rental_id is not None:
            rentals_seen.setdefault((customer_id, month), set()).add(int(rental_id))
            customer_rentals.setdefault(customer_id, set()).add(int(rental_id))
            scope_rentals_by_month[month].add(int(rental_id))
            assets_seen.setdefault((customer_id, month), set()).update(
                asset_id for asset_id, _, _ in lines
            )
        add_method_total(methods, customer_id, row["method"], column, amount)
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "asset_count": assets_seen})
    return dict(
        monthly=monthly,
        methods=methods,
        customer_rentals=customer_rentals,
        scope_rentals_by_month=scope_rentals_by_month,
        outside=outside,
        window=window,
        window_rental_count=len(window_rentals),
    )
