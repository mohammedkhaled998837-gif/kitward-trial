"""Maintenance return on investment: does the upkeep spend pay?

One read-only report over a half-open window ``[starts_at, ends_at)``
answering, per asset, what maintenance cost, what hire income the
same asset earned beside it, and whether the spend earned its keep.
Between the maintenance cost report and the lifetime ROI ranking,
this one judges the maintenance money itself. Attribution:

- Cost counts ``done`` orders *starting* in the window at final
  recorded cost, the rule the cost/budget/profit reports share.
  Open orders starting in the window are ``committed_cents``, not
  spend; cancelled orders count nowhere.
- *Preventive* means the order kind matches a service plan name for
  the asset, case-insensitively (a plan's name becomes its orders'
  kind, so a manual order of that kind counts too, as in plan
  coverage; inactive plans still classify). The rest is *corrective*.
- Revenue is ``rental``/``late``/``damage`` charges created in the
  window, split across reservation lines with sign-carrying
  remainder to the first line by asset code, as the ROI ranking
  splits them. Cleaning/delivery/other are pass-throughs, excluded.
- Downtime is merged window-clipped overlap of done orders, so an
  order started earlier still downs the asset inside the window
  (its cost landed earlier) and overlaps never double-count.
  Exposure runs from max(registration, window start); assets
  registered at/after ``ends_at`` are excluded and counted.
  Retired/lost assets stay in, status shown.

``maintenance_roi_percent`` is net (revenue less cost) as a percent
of cost: 100% means twice the upkeep earned back. Bands/ranking use
the exact fraction, worst first; percents round half-up 2dp only for
presentation. No spend invents no ratio: ``no_spend``/``idle``,
``None`` ratios, ranked after spenders. ``lost_revenue_estimate``
values downtime at the current daily rate, a memo never in net.
Depot/category are current register values.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.asset_report_support import single_asset_entry
from kitward.maintenance_effectiveness_scoring import checked_filters as _checked_filters
from kitward.maintenance_effectiveness_scoring import checked_window as _checked_window
from kitward.maintenance_effectiveness_scoring import rollup_by
from kitward.maintenance_roi_cohort import load as _load
from kitward.maintenance_roi_scoring import (
    BANDS,
    Instant,
)
from kitward.maintenance_roi_scoring import absorb as _absorb
from kitward.maintenance_roi_scoring import blank as _blank
from kitward.maintenance_roi_scoring import checked_limit as _checked_limit
from kitward.maintenance_roi_scoring import finish as _finish
from kitward.maintenance_roi_scoring import merged_seconds as _merged_seconds
from kitward.maintenance_roi_scoring import rounded_cents as _rounded_cents
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import TrendCall, trend_report
from kitward.trend_support import report_rows as _report_rows
from kitward.trend_support import rounded as _two_decimals

__all__ = [
    "BANDS",
    "Instant",
    "asset_maintenance_roi",
    "maintenance_roi_report",
    "maintenance_roi_rows",
]


@trend_report("depot_code", "category_code", "limit")
def maintenance_roi_report(call: TrendCall) -> dict[str, Any]:
    """Maintenance ROI per asset, worst first. Read-only.

    ``limit`` caps returned rows after ranking; totals, rollups and
    months cover every selected asset. Unknown filters refuse.
    """
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    depot_code, category_code, limit = call.depot_code, call.category_code, call.limit
    start, end = _checked_window(starts_at, ends_at)
    limit = _checked_limit(limit)
    depot_filter, category_filter = _checked_filters(store, depot_code, category_code)
    start_text, end_text = format_instant(start), format_instant(end)

    cohort = _load(store, start, end, depot_filter, category_filter)
    figures = cohort.figures
    asset_rows = cohort.asset_rows
    kind_buckets = cohort.kind_buckets
    month_buckets = cohort.month_buckets
    excluded = cohort.excluded

    entries: list[dict[str, Any]] = []
    for asset_id, bucket in figures.items():
        asset = asset_rows[asset_id]
        bucket["downtime_seconds"] = _merged_seconds(bucket["downtime_intervals"])
        bucket["rented_seconds"] = _merged_seconds(bucket["rented_intervals"])
        bucket["lost_revenue_estimate_cents"] = _rounded_cents(
            Fraction(bucket["downtime_seconds"] * int(asset["daily_rate_cents"]), SECONDS_PER_DAY)
        )
        entries.append(
            {
                "asset_code": asset["code"],
                "name": asset["name"],
                "depot_code": asset["depot_code"],
                "category_code": asset["category_code"],
                "status": asset["status"],
                "daily_rate_cents": asset["daily_rate_cents"],
                **_finish(bucket),
            }
        )

    def sort_key(entry: dict[str, Any]) -> tuple[Any, ...]:
        roi = entry["_roi"]
        if roi is None:
            return (1, Fraction(0), -int(entry["net_cents"]), entry["asset_code"])
        return (0, roi, int(entry["net_cents"]), entry["asset_code"])

    entries.sort(key=sort_key)
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
        del entry["_roi"]

    def rollup(key: str) -> list[dict[str, Any]]:
        return rollup_by(
            figures, asset_rows, key, blank=_blank, absorb=_absorb, finish=_finish, drop="_roi"
        )

    totals_bucket = _blank()
    for bucket in figures.values():
        _absorb(totals_bucket, bucket)
    totals = _finish(totals_bucket)
    del totals["_roi"]
    totals["asset_count"] = len(entries)
    totals["loss_making_count"] = sum(1 for e in entries if e["band"] == "loss_making")
    totals["flagged_count"] = sum(1 for e in entries if e["flags"])

    by_kind = sorted(kind_buckets.values(), key=lambda k: (-k["cost_cents"], k["kind"].casefold()))
    by_month = []
    for key in sorted(month_buckets):
        month = month_buckets[key]
        net = month["revenue_cents"] - month["maintenance_cost_cents"]
        cost = month["maintenance_cost_cents"]
        by_month.append({"month": key, "maintenance_orders": month["orders"],
            "maintenance_cost_cents": cost, "revenue_cents": month["revenue_cents"],
            "net_cents": net,
            "maintenance_roi_percent": _two_decimals(Fraction(net * 100, cost)) if cost else None,
        })  # fmt: skip

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": int((end - start).total_seconds()),
        "depot_code": depot_filter,
        "category_code": category_filter,
        "assets": entries[:limit] if limit is not None else entries,
        "asset_count": len(entries),
        "truncated": limit is not None and len(entries) > limit,
        "by_band": {band: sum(1 for e in entries if e["band"] == band) for band in BANDS},
        "by_depot": rollup("depot_code"),
        "by_category": rollup("category_code"),
        "by_kind": by_kind,
        "by_month": by_month,
        "totals": totals,
        "excluded_not_in_service": excluded,
    }


def asset_maintenance_roi(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's ROI entry, keeping its fleet-wide rank."""
    return single_asset_entry(
        store,
        asset_code,
        lambda code: maintenance_roi_report(store, starts_at, ends_at),
        ("starts_at", "ends_at"),
        missing_template="asset {code} was not in service before {ends_at}",
    )


def maintenance_roi_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    return _report_rows(
        report,
        "assets",
        "report is not a maintenance ROI report",
        ("asset_code",),
        (
            "rank",
            "asset_code",
            "depot_code",
            "category_code",
            "status",
            "maintenance_orders",
            "maintenance_cost_cents",
            "preventive_cost_cents",
            "corrective_cost_cents",
            "revenue_cents",
            "net_cents",
            "maintenance_roi_percent",
            "band",
            "availability_percent",
            "downtime_days",
            "lost_revenue_estimate_cents",
        ),
    )
