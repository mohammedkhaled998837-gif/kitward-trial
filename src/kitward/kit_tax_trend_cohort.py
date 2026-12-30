"""Cohort loading for the kit tax trend report.

The set-based queries behind ``kit_tax_trend``: charges and their
rentals' lines in depot-then-asset order, split evenly across each
rental's lines with the sign-carrying remainder to the first line,
per-kit monthly tax shares floored per kit-month, and the
distinct / unkitted / unattributed reconciliation beside them,
floored per asset-month (per rental-month line-less) so the three
beside parts sum to the window exactly whatever the kits overlap.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _add_share, _blank_month, _finalise
from kitward.scoped_trend_support import BESIDE_PREFIXES as PREFIXES
from kitward.scoped_trend_support import (
    aggregate_setup,
    beside_seen,
    charge_reservation_lines,
    charge_rows,
    finish_beside_counts,
    finish_seen_counts,
    split_parts,
)
from kitward.store import Store

__all__ = ["PREFIXES", "aggregates"]


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
    tax_percent: int,
) -> dict[str, Any]:
    """Per-kit monthly tax shares, plus reconciliation figures.

    Two set-based queries (charges, their rentals' lines ordered
    depot then asset code). Kit cells floor per kit-month; the
    distinct/unkitted figures floor per asset-month and line-less
    charges per rental-month, so the three beside parts sum to the
    window exactly whatever the kits overlap.
    """
    blank, monthly, _scope_rentals_by_month, window_rentals = aggregate_setup(segments)
    asset_cells: dict[tuple[int, str], dict[str, Any]] = {}
    stray_cells: dict[tuple[int, str], dict[str, Any]] = {}
    kinds: dict[int, dict[str, int]] = {}
    kind_counts: dict[int, dict[str, int]] = {}
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_rentals: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    beside_rentals, beside_customers = beside_seen(blank)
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
            cell = stray_cells.setdefault((rental_id, month), _blank_month(blank[month]))
            _add_share(cell, kind, amount)
            beside_rentals["unattributed"][month].add(rental_id)
            beside_customers["unattributed"][month].add(customer_id)
            continue
        held: dict[int, set[int]] = {}
        for part, asset_id in split_parts(amount, lines):
            asset_cell = asset_cells.setdefault((asset_id, month), _blank_month(blank[month]))
            _add_share(asset_cell, kind, part)
            kit_ids = kits_of_asset.get(asset_id, [])
            prefix = "distinct" if kit_ids else "unkitted"
            beside_rentals[prefix][month].add(rental_id)
            beside_customers[prefix][month].add(customer_id)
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
    for cell in (*monthly.values(), *asset_cells.values(), *stray_cells.values()):
        _finalise(cell, tax_percent)
    beside = {
        prefix: {month: _blank_month(segment) for month, segment in blank.items()}
        for prefix in PREFIXES
    }
    for (asset_id, month), cell in asset_cells.items():
        prefix = "distinct" if kits_of_asset.get(asset_id) else "unkitted"
        for key in _SUM_KEYS:
            beside[prefix][month][key] += int(cell[key])
    for (_rental_id, month), cell in stray_cells.items():
        for key in _SUM_KEYS:
            beside["unattributed"][month][key] += int(cell[key])
    finish_beside_counts(
        beside, {"rental_count": beside_rentals, "customer_count": beside_customers}
    )
    # Window base and tax are sums of the floored, rounded beside
    # cells, never a fresh floor of the window net.
    for key in ("taxable_base_cents", "tax_cents"):
        window[key] = sum(int(beside[prefix][month][key]) for prefix in PREFIXES for month in blank)
    window["total_with_tax_cents"] = window["charges_total_cents"] + window["tax_cents"]
    return dict(
        monthly=monthly,
        kinds=kinds,
        kind_counts=kind_counts,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        beside=beside,
        window=window,
        window_rental_count=len(window_rentals),
    )
