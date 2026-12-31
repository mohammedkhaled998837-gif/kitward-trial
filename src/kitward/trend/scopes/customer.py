"""Customer scope: the customer takes the whole charge, no split.

Depot/category filters scope by the rental's first line (depot
code, then asset code); a line-less charge is out of a filtered
scope and in an unfiltered one. With a finalising cell rule
(tax) excluded charges finalise on the same per-customer-month
basis, so scope + out-of-scope reconciles exactly. The metric's
own per-kind and in-scope tallies ride the two callbacks.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kitward.scoped_trend_support import (
    aggregate_setup,
    finish_seen_counts,
    segments_by_month,
)
from kitward.store import Store
from kitward.trend.scopes.cells import MetricCells
from kitward.trend.sources import ChargeRow, read_charges
from kitward.trend_support import CohortWindow

RecordKind = Callable[[int, str, int], None]
OnInScope = Callable[[ChargeRow], None]


def customer_scope(
    store: Store,
    cohort: CohortWindow,
    depot: str | None,
    category: str | None,
    cells: MetricCells,
    *,
    record_kind: RecordKind | None = None,
    on_in_scope: OnInScope | None = None,
    assets_from_all_lines: bool = False,
) -> dict[str, Any]:
    """Per-customer monthly whole charges in scope, plus reconciliation.

    ``assets_from_all_lines`` keeps the tax reading: a customer's
    asset count for a month counts every line of every charge
    that month once any charge that month is in scope.
    """
    start_text, end_text, segments = cohort
    blank = segments_by_month(segments)
    _blank, _monthly, scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    charges = read_charges(store, start_text, end_text)
    cellular = cells.finalise is not None
    month_cells: dict[tuple[int, str, bool], dict[str, Any]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    assets_seen: dict[tuple[int, str], set[int]] = {}
    customer_rentals: dict[int, set[int]] = {}
    customer_assets: dict[int, set[int]] = {}
    if cellular:
        outside: dict[str, Any] = dict.fromkeys(cells.sum_keys, 0)
        window: dict[str, Any] = dict.fromkeys(cells.sum_keys, 0)
    else:
        outside = cells.blank_month(segments[0])
        window = cells.blank_month(segments[0])
    for charge in charges:
        month, kind, amount = charge.month, charge.kind, charge.amount_cents
        window_rentals.add(charge.rental_id)
        home = charge.lines[0] if charge.lines else None
        in_scope = not (
            (depot is not None and (home is None or home.depot_code != depot))
            or (category is not None and (home is None or home.category_code != category))
        )
        if cellular:
            cell = month_cells.setdefault(
                (charge.customer_id, month, in_scope), cells.blank_month(blank[month])
            )
            cells.add_share(cell, kind, amount)
        else:
            cells.add_share(window, kind, amount)
            if in_scope:
                cell = month_cells.setdefault(
                    (charge.customer_id, month, True), cells.blank_month(blank[month])
                )
                cells.add_share(cell, kind, amount)
            else:
                cells.add_share(outside, kind, amount)
        if not in_scope:
            continue
        rentals_seen.setdefault((charge.customer_id, month), set()).add(charge.rental_id)
        customer_rentals.setdefault(charge.customer_id, set()).add(charge.rental_id)
        scope_rentals_by_month[month].add(charge.rental_id)
        if record_kind is not None:
            record_kind(charge.customer_id, kind, amount)
        if on_in_scope is not None:
            on_in_scope(charge)
        if not assets_from_all_lines:
            asset_ids = {line.asset_id for line in charge.lines}
            assets_seen.setdefault((charge.customer_id, month), set()).update(asset_ids)
            customer_assets.setdefault(charge.customer_id, set()).update(asset_ids)
    if assets_from_all_lines:
        for charge in charges:
            key = (charge.customer_id, charge.month)
            if (key[0], key[1], True) in month_cells:
                for line in charge.lines:
                    assets_seen.setdefault(key, set()).add(line.asset_id)
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    for (customer_id, month, in_scope), cell in month_cells.items():
        if cells.finalise is not None:
            cells.finalise(cell)
            for sum_key in cells.sum_keys:
                window[sum_key] += int(cell[sum_key])
                if not in_scope:
                    outside[sum_key] += int(cell[sum_key])
        if in_scope:
            monthly[(customer_id, month)] = cell
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "asset_count": assets_seen})
    return dict(
        monthly=monthly,
        customer_rentals=customer_rentals,
        customer_assets=customer_assets,
        scope_rentals_by_month=scope_rentals_by_month,
        outside=outside,
        window=window,
        window_charge_count=len(charges),
        window_rental_count=len(window_rentals),
    )
