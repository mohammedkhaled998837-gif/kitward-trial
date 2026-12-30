"""Kit deposit trend cohort: monthly custody loading.

The loading layer behind the kit deposit trend report: the set-based
aggregates that attribute each deposit taken or refunded to a rental's
lines in proportion to their snapshotted deposits, land each share in
every kit containing the asset, fold pre-window events into opening
custody balances, and total the distinct, unkitted and unattributed
reconciliation beside the window figures.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_deposit_trend import _SUM_KEYS, _add_event, _allocate, _blank_month
from kitward.asset_deposit_trend_cohort import feed_deposit_events
from kitward.scoped_trend_support import BESIDE_PREFIXES as PREFIXES
from kitward.scoped_trend_support import (
    aggregate_setup,
    beside_months,
    beside_seen,
    finish_beside_counts,
    finish_seen_counts,
)
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly custody, plus distinct/unkitted/stray figures.

    Events before the window fold into opening balances; three
    set-based queries: lines (depot then asset code), checkouts,
    marker refunds. A line share lands in every kit containing the
    asset; the distinct figures take it once.
    """
    start_text, end_text, segments = cohort
    blank, monthly, _scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    opening: dict[int, int] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_rentals: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    beside = beside_months(blank, _blank_month)
    beside_rentals, beside_customers = beside_seen(blank)
    beside_opening = dict.fromkeys(PREFIXES, 0)
    window = dict.fromkeys(_SUM_KEYS, 0)
    window_opening = 0

    def record(
        *,
        month: str | None,
        column: str,
        amount: int,
        required: int,
        rental_id: int | None,
        customer_id: int,
        lines: list[tuple[int, int]],
    ) -> None:
        """One custody event: ``month`` None means before the window."""
        nonlocal window_opening
        sign = 1 if column == "taken_cents" else -1
        if month is None:
            window_opening += sign * amount
        else:
            window[column] += amount
            window["net_custody_cents"] += sign * amount
            window["required_cents"] += required
            if rental_id is not None:
                window_rentals.add(rental_id)
        if not lines:
            if month is None:
                beside_opening["unattributed"] += sign * amount
            else:
                _add_event(beside["unattributed"][month], column, amount, required, amount)
                if rental_id is not None:
                    beside_rentals["unattributed"][month].add(rental_id)
                beside_customers["unattributed"][month].add(customer_id)
            return
        parts = _allocate(amount, [weight for _asset, weight in lines])
        held: dict[int, set[int]] = {}
        for (asset_id, weight), part in zip(lines, parts, strict=True):
            kit_ids = kits_of_asset.get(asset_id, [])
            prefix = "distinct" if kit_ids else "unkitted"
            if month is None:
                beside_opening[prefix] += sign * part
            else:
                _add_event(beside[prefix][month], column, part, weight, amount)
                if rental_id is not None:
                    beside_rentals[prefix][month].add(rental_id)
                beside_customers[prefix][month].add(customer_id)
            for kit_id in kit_ids:
                if month is None:
                    opening[kit_id] = opening.get(kit_id, 0) + sign * part
                    continue
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                _add_event(cell, column, part, weight, amount)
                held.setdefault(kit_id, set()).add(asset_id)
                if rental_id is not None:
                    rentals_seen.setdefault((kit_id, month), set()).add(rental_id)
                    kit_rentals.setdefault(kit_id, set()).add(rental_id)
                customers_seen.setdefault((kit_id, month), set()).add(customer_id)
                kit_customers.setdefault(kit_id, set()).add(customer_id)
        if month is not None:
            for kit_id, assets_held in held.items():
                members = {int(member["asset_id"]) for member in components[kit_id]}
                cell = monthly[(kit_id, month)]
                key = "whole_event_count" if members <= assets_held else "partial_event_count"
                cell[key] = int(cell.get(key, 0)) + 1

    feed_deposit_events(store, start_text, end_text, window, record, customer=True)
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_beside_counts(
        beside, {"rental_count": beside_rentals, "customer_count": beside_customers}
    )
    return dict(
        monthly=monthly,
        opening=opening,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        beside=beside,
        beside_opening=beside_opening,
        window=window,
        window_opening=window_opening,
        window_rental_count=len(window_rentals),
    )
