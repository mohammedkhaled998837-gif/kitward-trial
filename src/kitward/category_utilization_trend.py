"""Monthly booked-utilisation trend per category: is each kind of
plant being hired more or less as the months pass, and where did
the rest of its time go? The half-open window splits at UTC
calendar month boundaries, so a hire straddling a boundary
contributes its clipped part to each month and one touching a
month only at an endpoint counts in neither. Partly covered
months are ``complete: False``; percentages use the covered part.
An asset belongs to its current register category (no register
history, so a recategorised asset's past follows its present
category) and exposure runs from the later of window start and
registration. Assets registered at or after the window end, and
retired or lost assets, are excluded and counted. Every
registered category appears, empty included, zero-filled and
unrated. Unlike the demand trend's gross seconds, this reads
booked time against hireable exposure.

Each category-month's exposure splits exactly into booked,
maintenance, transfer and idle asset-seconds. Booked is merged
``confirmed``/``fulfilled`` reservation lines per asset;
maintenance is ``done``/``in_progress`` orders, transfer is
``received``/``in_transit`` transfers, matching the downtime and
utilisation-gap reports. Overlaps attribute booked first, then
maintenance, then transfer, so utilisation never exceeds 100
percent; drafts, cancellations and expiries contribute nothing.
Change is in percentage points, exactly: monthly deltas, last
minus first exposed month, least-squares slope, and momentum
(second calendar half minus the first). Direction reads the
exact slope: beyond half a point a month is improving or
declining, inside it stable, fewer than two exposed months
``insufficient_data``. Percentages round half-up to two decimals
only for reporting; seconds and decisions are exact. A category
filter keeps the fleet rank with fleet totals intact; a depot
filter narrows assets everywhere; ``limit`` caps the list only.
Read-only.
"""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.category_utilization_trend_cohort import load as _load
from kitward.category_utilization_trend_reading import Instant
from kitward.category_utilization_trend_reading import moment as _moment
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import require_registered_code as _require
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import MAX_WINDOW_DAYS, TrendCall, trend_report
from kitward.trend_support import UTILIZATION_BANDS as _BANDS
from kitward.trend_support import UTILIZATION_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import UTILIZATION_SPLIT_KEYS as _SPLIT_KEYS
from kitward.trend_support import calendar_months as _months
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import shown_percent as _shown
from kitward.trend_support import utilization_entries as _utilization_entries
from kitward.trend_support import utilization_month_rows as _month_rows
from kitward.trend_support import utilization_percent as _percent
from kitward.validation import require_code

__all__ = ["Instant"]


def _build(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    cap = _checked_limit(limit)
    category_filter = (
        _require(store, "categories", category_code, field="category_code")
        if category_code
        else None
    )
    depot_filter = _require(store, "depots", depot_code, field="depot_code") if depot_code else None
    months = _months(start, end)
    data = _load(store, start, end, months, depot_filter=depot_filter)
    categories = data.categories
    buckets = data.buckets
    fleet_buckets = data.fleet_buckets
    asset_counts = data.asset_counts
    depots_seen = data.depots_seen
    excluded_retired = data.excluded_retired
    excluded_future = data.excluded_future
    scoped_assets = data.scoped_assets

    fleet_months = _month_rows(months, fleet_buckets, fleet_buckets)
    entries, exact = _utilization_entries(
        categories,
        months,
        fleet_buckets,
        buckets,
        asset_counts,
        head=lambda row, code: {
            "category_code": code,
            "name": row["name"],
            "asset_count": asset_counts[code],
            "depot_count": len(depots_seen[code]),
        },
        extra_checks=lambda row, code: (),
    )
    ranked = sorted(
        entries,
        key=lambda e: (
            exact[e["category_code"]] is None,
            -(exact[e["category_code"]] or Fraction(0)),
            -e["booked_seconds"],
            e["category_code"],
        ),
    )
    for rank, entry in enumerate(ranked, start=1):
        entry["rank"] = rank
    rated = [entry for entry in ranked if exact[entry["category_code"]] is not None]
    fleet_totals = {
        f"{k}_seconds": sum(i[f"{k}_seconds"] for i in fleet_months) for k in _SPLIT_KEYS
    }
    selected = [
        e for e in ranked if category_filter is None or e["category_code"] == category_filter
    ]
    truncated = cap is not None and len(selected) > cap
    report = {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "category_code": category_filter,
        "depot_code": depot_filter,
        "categories": selected[:cap] if truncated else selected,
        "category_count": len(selected[:cap]) if truncated else len(selected),
        "truncated": truncated,
        "fleet_months": fleet_months,
        "totals": {
            "category_count": len(categories),
            "asset_count": scoped_assets,
            "excluded_retired_or_lost": excluded_retired,
            "excluded_not_in_service": excluded_future,
            "month_count": len(months),
            **fleet_totals,
            "utilization_percent": _shown(
                _percent(fleet_totals["booked_seconds"], fleet_totals["exposure_seconds"])
            ),
            "band_counts": {n: sum(1 for e in entries if e["band"] == n) for n in _BANDS},
            "direction_counts": {n: sum(e["direction"] == n for e in entries) for n in _DIRECTIONS},
            "best_category": rated[0]["category_code"] if rated else None,
            "worst_category": rated[-1]["category_code"] if rated else None,
        },
    }
    return report, ranked


@trend_report("category_code", "depot_code", "limit")
def category_utilization_trend_report(call: TrendCall) -> dict[str, Any]:
    """Ranked monthly booked utilisation per category; read-only.

    ``limit`` caps the ranked list only. See the module docstring.
    """
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    category_code, depot_code, limit = call.category_code, call.depot_code, call.limit
    report, _ = _build(
        store,
        starts_at,
        ends_at,
        category_code=category_code,
        depot_code=depot_code,
        limit=limit,
    )
    return report


def category_utilization_trend(
    store: Store,
    category_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """One category's trend at fleet rank; unknown is ``category_not_found``."""
    code = require_code(category_code, field="category_code")
    report, ranked = _build(store, starts_at, ends_at, depot_code=depot_code)
    for entry in ranked:
        if entry["category_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "category": entry,
                "fleet_months": report["fleet_months"],
                "totals": report["totals"],
            }
    raise NotFoundError(f"no category with code {code!r}", code="category_not_found")


category_utilization_trend_rows = _scoped_rows_fn(
    "category",
    "report must come from the category trend",
    entry_fields=("category_code", "rank", "direction", "band"),
    entries_key="categories",
    required_entry_keys=("category_code",),
    required_period_keys=("month",),
)
