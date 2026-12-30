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
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_roi_cohort import load as _load
from kitward.maintenance_roi_scoring import BANDS, MAX_WINDOW_DAYS, SECONDS_PER_DAY, Instant
from kitward.maintenance_roi_scoring import absorb as _absorb
from kitward.maintenance_roi_scoring import blank as _blank
from kitward.maintenance_roi_scoring import checked_limit as _checked_limit
from kitward.maintenance_roi_scoring import finish as _finish
from kitward.maintenance_roi_scoring import instant as _instant
from kitward.maintenance_roi_scoring import merged_seconds as _merged_seconds
from kitward.maintenance_roi_scoring import rounded_cents as _rounded_cents
from kitward.maintenance_roi_scoring import two_decimals as _two_decimals
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

__all__ = [
    "BANDS",
    "Instant",
    "asset_maintenance_roi",
    "maintenance_roi_report",
    "maintenance_roi_rows",
]


def maintenance_roi_report(
    store: Store, starts_at: Instant, ends_at: Instant, *,
    depot_code: str | None = None, category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Maintenance ROI per asset, worst first. Read-only.

    ``limit`` caps returned rows after ranking; totals, rollups and
    months cover every selected asset. Unknown filters refuse.
    """
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    if end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError(f"window must span at most {MAX_WINDOW_DAYS} days", code="bad_window")
    limit = _checked_limit(limit)
    depot_filter = category_filter = None
    if depot_code is not None:
        depot_filter = require_code(depot_code, field="depot_code")
        if store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_filter,)) is None:
            raise NotFoundError(f"no depot with code {depot_filter!r}", code="depot_not_found")
    if category_code is not None:
        category_filter = require_code(category_code, field="category_code")
        found = store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_filter,))
        if found is None:
            raise NotFoundError(f"no category {category_filter!r}", code="category_not_found")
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
        entries.append({
            "asset_code": asset["code"], "name": asset["name"],
            "depot_code": asset["depot_code"], "category_code": asset["category_code"],
            "status": asset["status"], "daily_rate_cents": asset["daily_rate_cents"],
            **_finish(bucket),
        })  # fmt: skip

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
        groups: dict[str, dict[str, Any]] = {}
        counts: dict[str, int] = {}
        for asset_id, bucket in figures.items():
            name = str(asset_rows[asset_id][key])
            _absorb(groups.setdefault(name, _blank()), bucket)
            counts[name] = counts.get(name, 0) + 1
        result = []
        for name in sorted(groups):
            finished = _finish(groups[name])
            del finished["_roi"]
            result.append({key: name, "asset_count": counts[name], **finished})
        return result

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
        by_month.append({
            "month": key, "maintenance_orders": month["orders"],
            "maintenance_cost_cents": cost, "revenue_cents": month["revenue_cents"],
            "net_cents": net,
            "maintenance_roi_percent": _two_decimals(Fraction(net * 100, cost)) if cost else None,
        })  # fmt: skip

    return {
        "starts_at": start_text, "ends_at": end_text,
        "window_seconds": int((end - start).total_seconds()),
        "depot_code": depot_filter, "category_code": category_filter,
        "assets": entries[:limit] if limit is not None else entries,
        "asset_count": len(entries), "truncated": limit is not None and len(entries) > limit,
        "by_band": {band: sum(1 for e in entries if e["band"] == band) for band in BANDS},
        "by_depot": rollup("depot_code"), "by_category": rollup("category_code"),
        "by_kind": by_kind, "by_month": by_month, "totals": totals,
        "excluded_not_in_service": excluded,
    }  # fmt: skip


def asset_maintenance_roi(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's ROI entry, keeping its fleet-wide rank."""
    code = require_code(asset_code, field="asset_code")
    report = maintenance_roi_report(store, starts_at, ends_at)
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return {"starts_at": report["starts_at"], "ends_at": report["ends_at"], **entry}
    exists = store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,))
    if exists is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    raise ValidationError(
        f"asset {code!r} was not in service before {report['ends_at']}", code="bad_time"
    )


def maintenance_roi_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or any(
        not isinstance(entry, Mapping) or "asset_code" not in entry for entry in assets
    ):
        raise ValidationError("report is not a maintenance ROI report", code="bad_report")
    keys = (
        "rank", "asset_code", "depot_code", "category_code", "status",
        "maintenance_orders", "maintenance_cost_cents", "preventive_cost_cents",
        "corrective_cost_cents", "revenue_cents", "net_cents",
        "maintenance_roi_percent", "band", "availability_percent", "downtime_days",
        "lost_revenue_estimate_cents",
    )  # fmt: skip
    return [{key: entry[key] for key in keys} for entry in assets]
