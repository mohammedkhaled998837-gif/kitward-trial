"""Asset lifecycle cost: what each asset has cost, and earned, so far.

The whole-life account from in-service to ``as_of``. The register
carries no purchase price, so the capital basis is
``replacement_cents`` (the depreciation basis) and in-service is
``created_at``; revaluing an asset restates its lifecycle.

Lifecycle cost has two recorded parts: capital consumed
(straight-line depreciation of replacement less salvage over
``life_years`` 365-day years, prorated by exact age, capped at the
base; book value never below salvage) and maintenance (``done``
orders starting at or before ``as_of``; open orders are committed
money beside the total). Against it stands earned revenue: net
charges created at or before ``as_of``, split evenly across the
rental's reservation lines with the sign-carrying remainder to the
first line by depot then asset code, so attributed plus line-less
unattributed equals every charge. Deposits are custody, never
revenue. Headlines are exact: net position, cost recovery, cost and
revenue per booked day (confirmed/fulfilled lines clipped to the
asset's life, merged). Projections are labelled models: remaining
maintenance and revenue at lifetime run rates; no age, no
projection. Retired/lost stay in; future registrations are excluded
and counted, so a past ``as_of`` reproduces that day. Percentages
are exact rationals rounded half-up at presentation. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_lifecycle_cost_cohort import load as _load
from kitward.asset_lifecycle_cost_entry import asset_entry as _asset_entry
from kitward.asset_lifecycle_cost_entry import percent as _percent
from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import evaluation_instant as _evaluation_instant
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import registered_filter as _filter
from kitward.asset_report_support import report_asset_entry_fn as _report_asset_entry_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit

__all__ = [
    "Instant",
    "asset_lifecycle_cost",
    "lifecycle_cost_report",
    "lifecycle_cost_rows",
]

Instant = datetime | str

_BANDS = ("recovered", "near", "behind", "deep", "no_revenue", "no_cost")


def _sum(entries: list[dict[str, Any]], key: str) -> int:
    return sum(int(entry[key]) for entry in entries)


def lifecycle_cost_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    life_years: int = 10,
    salvage_percent: int = 10,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Whole-life cost/earnings per asset at ``as_of``, worst first.

    Ranked by net position then code. ``limit`` caps the list only;
    totals/rollups cover the scope. Filters narrow the scope.
    """
    moment = _evaluation_instant(as_of)
    life_years = _checked_int(life_years, field="life_years", minimum=1, maximum=50)
    salvage_percent = _checked_int(salvage_percent, field="salvage_percent", minimum=0, maximum=90)
    cap = _checked_limit(limit)
    depot_filter = _filter(store, "depots", depot_code, field="depot_code")
    category_filter = _filter(store, "categories", category_code, field="category_code")

    cohort = _load(store, moment, depot_filter, category_filter)
    in_scope = cohort.rows
    maintenance = cohort.maintenance
    booked_seconds = cohort.booked_seconds
    hires = cohort.hires
    revenue = cohort.revenue
    unattributed_cents = cohort.unattributed_cents
    total_charges_cents = cohort.total_charges_cents
    excluded_count = cohort.excluded_count
    excluded_cents = cohort.excluded_cents

    entries = [
        _asset_entry(
            row,
            as_of=moment,
            life_years=life_years,
            salvage_percent=salvage_percent,
            maintenance=maintenance[int(row["id"])],
            booked_seconds=booked_seconds[int(row["id"])],
            hires=hires[int(row["id"])],
            revenue_cents=revenue[int(row["id"])],
        )
        for row in in_scope
    ]
    entries.sort(key=lambda entry: (entry["net_position_cents"], entry["asset_code"]))
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank

    def rollup(table: str, key: str) -> list[dict[str, Any]]:
        result = []
        for registered in store.fetch_all(f"SELECT code FROM {table} ORDER BY code"):  # noqa: S608
            group = [entry for entry in entries if entry[key] == registered["code"]]
            group_cost = _sum(group, "lifecycle_cost_cents")
            group_revenue = _sum(group, "revenue_cents")
            result.append(
                {
                    key: registered["code"],
                    "asset_count": len(group),
                    "replacement_cents": _sum(group, "replacement_cents"),
                    "accumulated_depreciation_cents": _sum(group, "accumulated_depreciation_cents"),
                    "maintenance_cents": _sum(group, "maintenance_cents"),
                    "lifecycle_cost_cents": group_cost,
                    "revenue_cents": group_revenue,
                    "net_position_cents": group_revenue - group_cost,
                    "cost_recovery_percent": _percent(group_revenue, group_cost),
                }
            )
        return result

    total_cost = _sum(entries, "lifecycle_cost_cents")
    total_revenue = _sum(entries, "revenue_cents")
    projected = [entry for entry in entries if entry["projected_total_lifecycle_cents"] is not None]
    totals = {
        "asset_count": len(entries),
        "replacement_cents": _sum(entries, "replacement_cents"),
        "salvage_cents": _sum(entries, "salvage_cents"),
        "accumulated_depreciation_cents": _sum(entries, "accumulated_depreciation_cents"),
        "book_value_cents": _sum(entries, "book_value_cents"),
        "maintenance_cents": _sum(entries, "maintenance_cents"),
        "committed_maintenance_cents": _sum(entries, "committed_maintenance_cents"),
        "lifecycle_cost_cents": total_cost,
        "revenue_cents": total_revenue,
        "unattributed_revenue_cents": unattributed_cents,
        "total_charges_cents": total_charges_cents,
        "net_position_cents": total_revenue - total_cost,
        "cost_recovery_percent": _percent(total_revenue, total_cost),
        "hires": _sum(entries, "hires"),
        "projected_asset_count": len(projected),
        "projected_total_lifecycle_cents": _sum(projected, "projected_total_lifecycle_cents"),
        "projected_net_position_cents": _sum(projected, "projected_net_position_cents"),
        "excluded_not_in_service_count": excluded_count,
        "excluded_not_in_service_cents": excluded_cents,
    }
    return {
        "as_of": format_instant(moment),
        "life_years": life_years,
        "salvage_percent": salvage_percent,
        "assets": entries[:cap] if cap is not None else entries,
        "totals": totals,
        "by_band": {band: sum(1 for entry in entries if entry["band"] == band) for band in _BANDS},
        "by_depot": rollup("depots", "depot_code"),
        "by_category": rollup("categories", "category_code"),
    }


asset_lifecycle_cost = _report_asset_entry_fn(
    "asset_lifecycle_cost",
    lifecycle_cost_report,
    ("as_of", "life_years", "salvage_percent"),
    "One asset's lifecycle entry, keeping its fleet rank.",
)


lifecycle_cost_rows = _projected_rows_fn(
    "a lifecycle cost report",
    "rank asset_code depot_code category_code status age_days replacement_cents "
    "accumulated_depreciation_cents book_value_cents maintenance_cents "
    "lifecycle_cost_cents revenue_cents net_position_cents "
    "cost_recovery_percent band projected_total_lifecycle_cents",
)
