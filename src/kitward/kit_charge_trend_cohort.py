"""Kit charge trend cohort: monthly charge loading per kit.

The loading layer behind ``kit_charge_trend``: two set-based queries
(charges in the window, their rentals' lines ordered depot then asset
code) attribute each charge's even line shares in full to every kit
containing the asset, with distinct, unkitted and unattributed
figures reconciling beside the kit-attributed ones.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _KINDS, _SUM_KEYS, _add_share, _blank_month
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    charge_reservation_lines,
    charge_rows,
    finish_seen_counts,
    month_seen_sets,
    split_parts,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly shares, plus distinct/unkitted/stray figures.

    Two set-based queries (charges, their rentals' lines ordered depot
    then asset code). A line share lands in every kit containing the
    asset; the distinct figures take it once, unkitted shares and
    line-less charges total beside. Kind totals collect net shares and
    incidences per kit.
    """
    blank, monthly, _scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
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
        for reservation_id, lines in charge_reservation_lines(
            store, start_text, end_text, ("asset_id",)
        ).items()
    }
    charges = charge_rows(store, start_text, end_text)
    for charge in charges:
        rental_id, month = int(charge["rental_id"]), str(charge["month"])
        kind, amount = str(charge["kind"]), int(charge["amount_cents"])
        customer_id = int(charge["customer_id"])
        window_rentals.add(rental_id)
        _add_share(window, kind, amount)
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            _add_share(unattributed[month], kind, amount)
            stray_rentals[month].add(rental_id)
            stray_customers[month].add(customer_id)
            continue
        held: dict[int, set[int]] = {}
        for part, asset_id in split_parts(amount, lines):
            kit_ids = kits_of_asset.get(asset_id, [])
            if not kit_ids:
                _add_share(unkitted[month], kind, part)
                continue
            _add_share(distinct[month], kind, part)
            distinct_rentals[month].add(rental_id)
            distinct_customers[month].add(customer_id)
            for kit_id in kit_ids:
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                _add_share(cell, kind, part)
                held.setdefault(kit_id, set()).add(asset_id)
                rentals_seen.setdefault((kit_id, month), set()).add(rental_id)
                customers_seen.setdefault((kit_id, month), set()).add(customer_id)
                kit_rentals.setdefault(kit_id, set()).add(rental_id)
                kit_customers.setdefault(kit_id, set()).add(customer_id)
                kinds.setdefault(kit_id, dict.fromkeys(_KINDS, 0))[kind] += part
                kind_counts.setdefault(kit_id, dict.fromkeys(_KINDS, 0))[kind] += 1
        for kit_id, assets_held in held.items():
            members = {int(member["asset_id"]) for member in components[kit_id]}
            cell = monthly[(kit_id, month)]
            key = "whole_charge_count" if members <= assets_held else "partial_charge_count"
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
        kinds=kinds,
        kind_counts=kind_counts,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        distinct=distinct,
        unkitted=unkitted,
        unattributed=unattributed,
        window=window,
        window_rental_count=len(window_rentals),
    )
