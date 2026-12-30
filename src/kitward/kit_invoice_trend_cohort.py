"""Cohort loading for the kit invoice trend report.

Per-kit monthly invoice shares plus the distinct, unkitted and
unattributed reconciliation figures beside them; see
:mod:`kitward.kit_invoice_trend` for the attribution rules.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS, _blank_month
from kitward.asset_invoice_trend_cohort import (
    add_invoice,
    invoice_entries,
    invoice_shares,
)
from kitward.scoped_trend_support import BESIDE_PREFIXES as PREFIXES
from kitward.scoped_trend_support import (
    aggregate_setup,
    beside_months,
    beside_seen,
    finish_beside_counts,
    finish_seen_counts,
    invoice_reservation_lines,
)
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow

__all__ = ["PREFIXES", "aggregates"]


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
    tax_percent: int,
) -> dict[str, Any]:
    """Per-kit monthly invoice shares, plus reconciliation figures."""
    start_text, end_text, segments = cohort
    blank, monthly, _scope_rentals_by_month, _window_rentals = aggregate_setup(segments)
    rentals = invoice_entries(store, start_text, end_text, tax_percent)
    lines_by_reservation = {
        reservation_id: [int(line[0]) for line in lines]
        for reservation_id, lines in invoice_reservation_lines(
            store, start_text, end_text, ("asset_id",)
        ).items()
    }
    rentals_seen: dict[tuple[int, str], set[int]] = {}
    customers_seen: dict[tuple[int, str], set[int]] = {}
    kit_rentals: dict[int, set[int]] = {}
    kit_customers: dict[int, set[int]] = {}
    beside = beside_months(blank, _blank_month)
    beside_rentals, beside_customers = beside_seen(blank)
    window = dict.fromkeys(_SUM_KEYS, 0)

    add = add_invoice

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        customer_id = int(rental["customer_id"])
        whole = rental["whole"]
        add(window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(beside["unattributed"][month], whole)
            beside_rentals["unattributed"][month].add(rental_id)
            beside_customers["unattributed"][month].add(customer_id)
            continue
        shares = invoice_shares(whole, len(lines))
        held_assets: dict[int, set[int]] = {}
        for asset_id, share in zip(lines, shares, strict=True):
            kit_ids = kits_of_asset.get(asset_id, [])
            prefix = "distinct" if kit_ids else "unkitted"
            add(beside[prefix][month], share)
            beside_rentals[prefix][month].add(rental_id)
            beside_customers[prefix][month].add(customer_id)
            for kit_id in kit_ids:
                cell = monthly.setdefault((kit_id, month), _blank_month(blank[month]))
                add(cell, share)
                held_assets.setdefault(kit_id, set()).add(asset_id)
                rentals_seen.setdefault((kit_id, month), set()).add(rental_id)
                customers_seen.setdefault((kit_id, month), set()).add(customer_id)
                kit_rentals.setdefault(kit_id, set()).add(rental_id)
                kit_customers.setdefault(kit_id, set()).add(customer_id)
        for kit_id, assets_held in held_assets.items():
            if not whole["invoice_count"]:
                continue
            members = {int(member["asset_id"]) for member in components[kit_id]}
            cell = monthly[(kit_id, month)]
            key = "whole_invoice_count" if members <= assets_held else "partial_invoice_count"
            cell[key] = int(cell.get(key, 0)) + 1
    finish_seen_counts(monthly, {"rental_count": rentals_seen, "customer_count": customers_seen})
    finish_beside_counts(
        beside, {"rental_count": beside_rentals, "customer_count": beside_customers}
    )
    still_out = store.fetch_one(
        "SELECT COUNT(*) AS n FROM rentals WHERE status = 'out' AND checked_out_at < ?",
        (end_text,),
    )
    return dict(
        monthly=monthly,
        kit_rentals=kit_rentals,
        kit_customers=kit_customers,
        beside=beside,
        window=window,
        window_invoice_count=sum(int(r["whole"]["invoice_count"]) for r in rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
