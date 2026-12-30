"""Maintenance effectiveness: is the upkeep preventing breakdowns?

One read-only report over a half-open window ``[starts_at, ends_at)``
judging the *outcome* of maintenance, where the cost and ROI reports
judge its price. The cohort is ``done`` orders starting in the
window. An order is *preventive* when its kind matches a service
plan name for the asset, case-insensitively (inactive plans still
classify, as in plan coverage and the ROI report); the rest is
*corrective* -- work nobody planned.

Effectiveness is read from what happened next, within a repeat
window (30 days by default) after each order's recorded end:

- **First-time fix**: a cohort order is fixed first time when no
  corrective order (``done`` or ``in_progress``; scheduled work is a
  plan, cancelled work never happened) for the same asset starts in
  ``[order end, order end + repeat window]``, boundary included.
  Orders whose repeat window runs past ``ends_at`` cannot be judged
  from this window alone, so they are counted ``unjudged`` rather
  than assumed fixed -- a past window reproduces exactly.
- **Repeat failure**: a corrective cohort order whose start follows
  the nearest earlier ``done`` order's end by at most the repeat
  window. The gap is reported, so a repair that held two days reads
  differently from one that held twenty-nine.
- **Planned share**: preventive share of cohort orders, cost and
  recorded downtime, beside availability from merged window-clipped
  done-order downtime over exposure from registration.

The score is 0-100 from exact fractions: planned order share 30,
first-time-fix rate 30, freedom from repeat failures 20 (full when
nothing corrective was needed), availability 20. When no order can
be judged yet the first-time-fix component is unavailable and the
score renormalises over the rest instead of inventing a rate; with
no cohort orders at all the asset is ``unrated``. Bands and ranking
(worst first) use the exact score; percents round half-up 2dp only
for presentation. Depot and category are current register values.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kitward.asset_report_support import single_asset_entry
from kitward.maintenance_effectiveness_cohort import load as _load
from kitward.maintenance_effectiveness_scoring import (
    BANDS,
    MAX_LIMIT,
    MAX_REPEAT_DAYS,
    Instant,
    rollup_by,
)
from kitward.maintenance_effectiveness_scoring import absorb as _absorb
from kitward.maintenance_effectiveness_scoring import blank as _blank
from kitward.maintenance_effectiveness_scoring import checked as _checked
from kitward.maintenance_effectiveness_scoring import checked_filters as _checked_filters
from kitward.maintenance_effectiveness_scoring import checked_window as _checked_window
from kitward.maintenance_effectiveness_scoring import finish as _finish
from kitward.maintenance_effectiveness_scoring import merged_seconds as _merged_seconds
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import none_last_key
from kitward.trend_support import report_rows as _report_rows

__all__ = [
    "BANDS",
    "Instant",
    "asset_maintenance_effectiveness",
    "maintenance_effectiveness_report",
    "maintenance_effectiveness_rows",
]


def maintenance_effectiveness_report(store: Store, starts_at: Instant, ends_at: Instant, *,
    repeat_window_days: int = 30, depot_code: str | None = None,
    category_code: str | None = None, limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Maintenance effectiveness per asset, worst first. Read-only.

    ``limit`` caps returned rows after ranking; totals, rollups,
    kinds and months cover every selected asset. Unknown filters
    refuse with a typed not-found.
    """
    start, end = _checked_window(starts_at, ends_at)
    repeat_days = _checked(
        repeat_window_days, field="repeat_window_days", low=1, high=MAX_REPEAT_DAYS
    )
    assert repeat_days is not None
    limit = _checked(limit, field="limit", low=1, high=MAX_LIMIT)
    depot_filter, category_filter = _checked_filters(store, depot_code, category_code)
    start_text, end_text = format_instant(start), format_instant(end)
    repeat = timedelta(days=repeat_days)

    cohort = _load(store, start, end, repeat, depot_filter, category_filter)
    figures = cohort.figures
    asset_rows = cohort.asset_rows
    kind_buckets = cohort.kind_buckets
    month_buckets = cohort.month_buckets
    excluded = cohort.excluded

    entries: list[dict[str, Any]] = []
    for asset_id, bucket in figures.items():
        asset = asset_rows[asset_id]
        bucket["clipped_downtime_seconds"] = _merged_seconds(bucket["clipped_intervals"])
        entries.append(
            {
                "asset_code": asset["code"],
                "name": asset["name"],
                "depot_code": asset["depot_code"],
                "category_code": asset["category_code"],
                "status": asset["status"],
                **_finish(bucket),
            }
        )

    def sort_key(entry: dict[str, Any]) -> tuple[Any, ...]:
        return none_last_key(entry["_score"], entry["asset_code"])

    entries.sort(key=sort_key)
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
        del entry["_score"]

    def rollup(key: str) -> list[dict[str, Any]]:
        return rollup_by(
            figures, asset_rows, key, blank=_blank, absorb=_absorb, finish=_finish, drop="_score"
        )

    totals_bucket = _blank()
    for bucket in figures.values():
        _absorb(totals_bucket, bucket)
    totals = _finish(totals_bucket)
    del totals["_score"]
    totals["asset_count"] = len(entries)
    totals["ineffective_count"] = sum(1 for e in entries if e["band"] == "ineffective")
    totals["flagged_count"] = sum(1 for e in entries if e["flags"])

    by_kind = []
    for kind in sorted(kind_buckets.values(), key=lambda k: (-k["orders"], k["kind"].casefold())):
        finished = _finish(kind)
        del finished["_score"]
        by_kind.append({"kind": kind["kind"], "preventive": kind["preventive"], **finished})
    by_month = []
    for key in sorted(month_buckets):
        finished = _finish(month_buckets[key])
        del finished["_score"]
        by_month.append({"month": key, **finished})

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": int((end - start).total_seconds()),
        "repeat_window_days": repeat_days,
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


def asset_maintenance_effectiveness(
    store: Store,
    asset_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    repeat_window_days: int = 30,
) -> dict[str, Any]:
    """One asset's effectiveness entry, keeping its fleet-wide rank."""
    return single_asset_entry(
        store,
        asset_code,
        lambda code: maintenance_effectiveness_report(
            store, starts_at, ends_at, repeat_window_days=repeat_window_days
        ),
        ("starts_at", "ends_at", "repeat_window_days"),
        missing_template="asset {code} was not in service before {ends_at}",
    )


def maintenance_effectiveness_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    return _report_rows(
        report,
        "assets",
        "report is not a maintenance effectiveness report",
        ("asset_code",),
        (
            "rank",
            "asset_code",
            "depot_code",
            "category_code",
            "status",
            "orders",
            "preventive_orders",
            "corrective_orders",
            "planned_share_percent",
            "first_time_fix_percent",
            "repeat_orders",
            "repeat_rate_percent",
            "availability_percent",
            "effectiveness_score",
            "band",
        ),
    )
