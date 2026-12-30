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
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.maintenance_effectiveness_cohort import load as _load
from kitward.maintenance_effectiveness_scoring import (
    BANDS,
    MAX_LIMIT,
    MAX_REPEAT_DAYS,
    MAX_WINDOW_DAYS,
    Instant,
)
from kitward.maintenance_effectiveness_scoring import absorb as _absorb
from kitward.maintenance_effectiveness_scoring import blank as _blank
from kitward.maintenance_effectiveness_scoring import checked as _checked
from kitward.maintenance_effectiveness_scoring import finish as _finish
from kitward.maintenance_effectiveness_scoring import instant as _instant
from kitward.maintenance_effectiveness_scoring import merged_seconds as _merged_seconds
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_code

__all__ = [
    "BANDS",
    "Instant",
    "asset_maintenance_effectiveness",
    "maintenance_effectiveness_report",
    "maintenance_effectiveness_rows",
]


def maintenance_effectiveness_report(
    store: Store, starts_at: Instant, ends_at: Instant, *,
    repeat_window_days: int = 30, depot_code: str | None = None,
    category_code: str | None = None, limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Maintenance effectiveness per asset, worst first. Read-only.

    ``limit`` caps returned rows after ranking; totals, rollups,
    kinds and months cover every selected asset. Unknown filters
    refuse with a typed not-found.
    """
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    if end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError(f"window must span at most {MAX_WINDOW_DAYS} days", code="bad_window")
    repeat_days = _checked(
        repeat_window_days, field="repeat_window_days", low=1, high=MAX_REPEAT_DAYS
    )
    assert repeat_days is not None
    limit = _checked(limit, field="limit", low=1, high=MAX_LIMIT)
    depot_filter = category_filter = None
    if depot_code is not None:
        depot_filter = require_code(depot_code, field="depot_code")
        if store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_filter,)) is None:
            raise NotFoundError(f"no depot with code {depot_filter!r}", code="depot_not_found")
    if category_code is not None:
        category_filter = require_code(category_code, field="category_code")
        if store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_filter,)) is None:
            raise NotFoundError(f"no category {category_filter!r}", code="category_not_found")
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
        entries.append({
            "asset_code": asset["code"], "name": asset["name"],
            "depot_code": asset["depot_code"], "category_code": asset["category_code"],
            "status": asset["status"], **_finish(bucket),
        })  # fmt: skip

    def sort_key(entry: dict[str, Any]) -> tuple[Any, ...]:
        score = entry["_score"]
        if score is None:
            return (1, Fraction(0), entry["asset_code"])
        return (0, score, entry["asset_code"])

    entries.sort(key=sort_key)
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
        del entry["_score"]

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
            del finished["_score"]
            result.append({key: name, "asset_count": counts[name], **finished})
        return result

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
        "starts_at": start_text, "ends_at": end_text,
        "window_seconds": int((end - start).total_seconds()),
        "repeat_window_days": repeat_days,
        "depot_code": depot_filter, "category_code": category_filter,
        "assets": entries[:limit] if limit is not None else entries,
        "asset_count": len(entries), "truncated": limit is not None and len(entries) > limit,
        "by_band": {band: sum(1 for e in entries if e["band"] == band) for band in BANDS},
        "by_depot": rollup("depot_code"), "by_category": rollup("category_code"),
        "by_kind": by_kind, "by_month": by_month, "totals": totals,
        "excluded_not_in_service": excluded,
    }  # fmt: skip


def asset_maintenance_effectiveness(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant,
    *, repeat_window_days: int = 30,
) -> dict[str, Any]:  # fmt: skip
    """One asset's effectiveness entry, keeping its fleet-wide rank."""
    code = require_code(asset_code, field="asset_code")
    report = maintenance_effectiveness_report(
        store, starts_at, ends_at, repeat_window_days=repeat_window_days
    )
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "repeat_window_days": report["repeat_window_days"],
                **entry,
            }
    exists = store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,))
    if exists is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    raise ValidationError(
        f"asset {code!r} was not in service before {report['ends_at']}", code="bad_time"
    )


def maintenance_effectiveness_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or any(
        not isinstance(entry, Mapping) or "asset_code" not in entry for entry in assets
    ):
        raise ValidationError("report is not a maintenance effectiveness report", code="bad_report")
    keys = (
        "rank", "asset_code", "depot_code", "category_code", "status", "orders",
        "preventive_orders", "corrective_orders", "planned_share_percent",
        "first_time_fix_percent", "repeat_orders", "repeat_rate_percent",
        "availability_percent", "effectiveness_score", "band",
    )  # fmt: skip
    return [{key: entry[key] for key in keys} for entry in assets]
