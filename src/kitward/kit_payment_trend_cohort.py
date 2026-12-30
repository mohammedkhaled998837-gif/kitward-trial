"""Cohort loading for the kit payment trend report.

The set-based queries behind ``kit_payment_trend``: settlement rows
and their rentals' lines in depot-then-asset order, each settlement
split evenly across its rental's lines with the sign-carrying
remainder to the first line, every line's share attributed in full
to each kit containing the asset, and the distinct / unkitted /
unattributed figures beside them so the three parts reconcile to
every settlement row in the window.
"""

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

__all__ = ["CASH", "add", "aggregates"]

CASH = ("payments_cents", "refunds_cents")


def add(month: dict[str, Any], column: str, share: int, *, incidence: bool) -> None:
    """Add one share; cash incidences count once per touched group."""
    _add_share(month, column, share)
    if column in CASH and not incidence:
        month["settlement_count"] -= 1


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly shares, plus distinct/unkitted/stray figures.

    Two set-based queries (settlements, their rentals' lines ordered
    depot then asset code). A line share lands in every kit containing
    the asset; the distinct figures take it once, unkitted shares and
    no-line settlements total beside. Method totals collect net cash
    shares per kit.
    """
    blank, monthly, _scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    methods: dict[int, dict[str, int]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_rentals: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    distinct = blank_month_cells(blank, _blank_month)
    unkitted = blank_month_cells(blank, _blank_month)
    unattributed = blank_month_cells(blank, _blank_month)
    distinct_rentals = month_seen_sets(blank)
    distinct_customers = month_seen_sets(blank)
    stray_rentals = month_seen_sets(blank)
    stray_customers = month_seen_sets(blank)
    window = dict.fromkeys(_SUM_KEYS, 0)
    lines_by_reservation = {
        reservation_id: [int(line[0]) for line in lines]
        for reservation_id, lines in settlement_reservation_lines(
            store, start_text, end_text, ("asset_id",)
        ).items()
    }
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
        if not lines:
            _add_share(unattributed[month], column, amount)
            if rental_id is not None:
                stray_rentals[month].add(int(rental_id))
            stray_customers[month].add(int(row["customer_id"]))
            continue
        held: dict[int, set[int]] = {}
        seen_distinct = seen_unkitted = False
        for part, asset_id in split_parts(amount, lines):
            kit_ids = kits_of_asset.get(asset_id, [])
            if not kit_ids:
                add(unkitted[month], column, part, incidence=not seen_unkitted)
                seen_unkitted = True
                continue
            add(distinct[month], column, part, incidence=not seen_distinct)
            seen_distinct = True
            distinct_rentals[month].add(int(rental_id))
            distinct_customers[month].add(int(row["customer_id"]))
            for kit_id in kit_ids:
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                add(cell, column, part, incidence=kit_id not in held)
                held.setdefault(kit_id, set()).add(asset_id)
                rentals_seen.setdefault((kit_id, month), set()).add(int(rental_id))
                customers_seen.setdefault((kit_id, month), set()).add(int(row["customer_id"]))
                kit_rentals.setdefault(kit_id, set()).add(int(rental_id))
                kit_customers.setdefault(kit_id, set()).add(int(row["customer_id"]))
                add_method_total(methods, kit_id, row["method"], column, part)
        if column in CASH:
            for kit_id, assets_held in held.items():
                members = {int(member["asset_id"]) for member in components[kit_id]}
                cell = monthly[(kit_id, month)]
                key = (
                    "whole_settlement_count"
                    if members <= assets_held
                    else "partial_settlement_count"
                )
                cell[key] = int(cell.get(key, 0)) + 1
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_seen_counts(
        distinct, {"rental_count": distinct_rentals, "customer_count": distinct_customers}
    )
    finish_seen_counts(
        unattributed, {"rental_count": stray_rentals, "customer_count": stray_customers}
    )
    return dict(
        monthly=monthly,
        methods=methods,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        distinct=distinct,
        unkitted=unkitted,
        unattributed=unattributed,
        window=window,
        window_rental_count=len(window_rentals),
    )
