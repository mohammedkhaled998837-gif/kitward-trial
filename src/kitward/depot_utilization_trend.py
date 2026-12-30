"""Monthly booked-utilization trend per depot: is each yard's
fleet being hired more or less as the months pass, and where did
the rest of its time go? The half-open window splits at UTC
calendar month boundaries, so a hire straddling a boundary
contributes its clipped part to each month and one touching a
month only at an endpoint counts in neither. Partly covered
months are ``complete: False``; percentages use the covered part.
An asset belongs to its current register home depot (no register
history, so a transferred asset's past follows its present home)
and exposure runs from the later of window start and registration.
Assets registered at or after the window end, and retired or lost
assets, are excluded and counted. Every registered depot appears,
empty and inactive included, zero-filled and unrated.

Each depot-month's exposure splits exactly into booked,
maintenance, transfer and idle asset-seconds. Booked is merged
``confirmed``/``fulfilled`` reservation lines per asset;
maintenance is ``done``/``in_progress`` orders, transfer is
``received``/``in_transit`` transfers, matching the downtime and
utilisation-gap reports. Overlaps attribute booked first, then
maintenance, then transfer, so utilisation never exceeds 100
percent; drafts, cancellations and expiries contribute nothing.
Change is in percentage points, exactly: monthly deltas against
the previous exposed month, last exposed month minus first, the
least-squares slope of exposed monthly percentages, and momentum
(second calendar half's utilisation minus the first half's).
Direction reads the exact slope: beyond half a point a month is
improving or declining, inside it stable, fewer than two exposed
months ``insufficient_data``. Percentages round half-up to two
decimals only for reporting; seconds are exact and decisions use
exact fractions. A depot filter keeps the fleet rank and fleet
months and totals cover every depot; a category filter narrows
the assets counted everywhere; ``limit`` caps the ranked list
only. Read-only.
"""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.category_utilization_trend_reading import BANDS as _BANDS
from kitward.category_utilization_trend_reading import DIRECTIONS as _DIRECTIONS
from kitward.category_utilization_trend_reading import SPLIT_KEYS as _SPLIT_KEYS
from kitward.category_utilization_trend_reading import Instant
from kitward.category_utilization_trend_reading import band as _band
from kitward.category_utilization_trend_reading import checked_limit as _checked_limit
from kitward.category_utilization_trend_reading import moment as _moment
from kitward.category_utilization_trend_reading import months as _months
from kitward.category_utilization_trend_reading import shown as _shown
from kitward.category_utilization_trend_reading import slope as _slope
from kitward.depot_utilization_trend_cohort import load as _load
from kitward.errors import ValidationError
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import pick_entry as _pick_entry
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import require_registered_code as _require
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.scoped_trend_support import single_entry as _single_entry
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.trend_support import exact_percent as _percent
from kitward.validation import require_code

__all__ = ["Instant"]


def _build(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    start, end = _moment(starts_at, field="starts_at"), _moment(ends_at, field="ends_at")
    if end <= start or end - start > timedelta(days=_MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and within ten years", code="bad_window")
    cap = _checked_limit(limit)
    depot_filter = _require(store, "depots", depot_code, field="depot_code") if depot_code else None
    category_filter = (
        _require(store, "categories", category_code, field="category_code")
        if category_code
        else None
    )
    months = _months(start, end)
    cohort = _load(store, start, end, months, category_filter=category_filter)
    depots = cohort.depots
    buckets = cohort.buckets
    fleet_buckets = cohort.fleet_buckets
    asset_counts = cohort.asset_counts
    excluded_retired = cohort.excluded_retired
    excluded_future = cohort.excluded_future
    scoped_assets = cohort.scoped_assets

    def month_rows(buckets_for: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        previous: Fraction | None = None
        for index, (label, segment_start, segment_end, complete) in enumerate(months):
            bucket = buckets_for[index]
            percent = _percent(bucket["booked_seconds"], bucket["exposure_seconds"])
            delta = percent - previous if percent is not None and previous is not None else None
            if percent is not None:
                previous = percent
            rows.append(
                {
                    "month": label,
                    "segment_start": format_instant(segment_start),
                    "segment_end": format_instant(segment_end),
                    "complete": complete,
                    **bucket,
                    "utilization_percent": _shown(percent),
                    "delta_percentage_points": _shown(delta),
                    "share_of_fleet_booked_percent": _shown(
                        _percent(bucket["booked_seconds"], fleet_buckets[index]["booked_seconds"])
                    ),
                }
            )
        return rows

    fleet_months = month_rows(fleet_buckets)
    entries: list[dict[str, Any]] = []
    exact: dict[str, Fraction | None] = {}
    for row in depots:
        code = str(row["code"])
        rows = month_rows(buckets[code])
        totals = {f"{k}_seconds": sum(i[f"{k}_seconds"] for i in rows) for k in _SPLIT_KEYS}
        overall = _percent(totals["booked_seconds"], totals["exposure_seconds"])
        exact[code] = overall
        percents = [
            (index, percent)
            for index, item in enumerate(rows)
            if (percent := _percent(item["booked_seconds"], item["exposure_seconds"])) is not None
        ]
        slope = _slope(percents)
        direction = (
            "insufficient_data"
            if slope is None
            else "stable"
            if abs(slope) <= Fraction(1, 2)
            else "improving"
            if slope > 0
            else "declining"
        )
        half = len(months) // 2

        def _util(part: list[dict[str, Any]]) -> Fraction | None:
            return _percent(
                sum(i["booked_seconds"] for i in part), sum(i["exposure_seconds"] for i in part)
            )

        first, second = (_util(rows[:half]), _util(rows[half:])) if half else (None, None)
        momentum = second - first if first is not None and second is not None else None
        idle_months = sum(1 for i in rows if i["exposure_seconds"] > 0 and not i["booked_seconds"])
        streak = longest = 0
        for item in rows:
            streak = (
                streak + 1 if item["exposure_seconds"] > 0 and not item["booked_seconds"] else 0
            )
            longest = max(longest, streak)
        checks = (
            ("declining", direction == "declining"),
            ("never_booked", totals["exposure_seconds"] > 0 and not totals["booked_seconds"]),
            ("mostly_idle", bool(idle_months) and idle_months * 2 >= len(percents)),
            ("maintenance_heavy", totals["maintenance_seconds"] > totals["booked_seconds"]),
            ("inactive_depot", not row["active"]),
            ("no_rentable_assets", asset_counts[code] == 0),
        )
        peak = max(percents, key=lambda item: item[1]) if percents else None
        trough = min(percents, key=lambda item: item[1]) if percents else None
        entries.append(
            {
                "depot_code": code,
                "name": row["name"],
                "active": bool(row["active"]),
                "asset_count": asset_counts[code],
                **totals,
                "utilization_percent": _shown(overall),
                "first_month_percent": _shown(percents[0][1]) if percents else None,
                "last_month_percent": _shown(percents[-1][1]) if percents else None,
                "change_percentage_points": (
                    _shown(percents[-1][1] - percents[0][1]) if len(percents) > 1 else None
                ),
                "slope_percentage_points_per_month": _shown(slope),
                "momentum_percentage_points": _shown(momentum),
                "direction": direction,
                "band": _band(overall, totals["booked_seconds"]),
                "peak_month": months[peak[0]][0] if peak else None,
                "trough_month": months[trough[0]][0] if trough else None,
                "active_months": sum(1 for i in rows if i["booked_seconds"] > 0),
                "idle_months": idle_months,
                "longest_idle_streak_months": longest,
                "reasons": [name for name, flagged in checks if flagged],
                "months": rows,
            }
        )

    ranked = _rank_entries(
        entries,
        lambda e: (
            exact[e["depot_code"]] is None,
            -(exact[e["depot_code"]] or Fraction(0)),
            -e["booked_seconds"],
            e["depot_code"],
        ),
    )
    rated = [entry for entry in ranked if exact[entry["depot_code"]] is not None]
    fleet_totals = {
        f"{k}_seconds": sum(i[f"{k}_seconds"] for i in fleet_months) for k in _SPLIT_KEYS
    }
    selected, truncated = _select_entries(
        ranked, code_key="depot_code", wanted=depot_filter, limit=cap
    )
    report = {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "depot_code": depot_filter,
        "category_code": category_filter,
        "depots": selected,
        "depot_count": len(selected),
        "truncated": truncated,
        "fleet_months": fleet_months,
        "totals": {
            "depot_count": len(depots),
            "asset_count": scoped_assets,
            "excluded_retired_or_lost": excluded_retired,
            "excluded_not_in_service": excluded_future,
            "month_count": len(months),
            **fleet_totals,
            "utilization_percent": _shown(
                _percent(fleet_totals["booked_seconds"], fleet_totals["exposure_seconds"])
            ),
            "band_counts": {n: sum(1 for e in entries if e["band"] == n) for n in _BANDS},
            "direction_counts": _direction_counts(entries, _DIRECTIONS),
            "best_depot": rated[0]["depot_code"] if rated else None,
            "worst_depot": rated[-1]["depot_code"] if rated else None,
        },
    }
    return report, ranked


def depot_utilization_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked monthly booked utilisation per depot; read-only.

    ``limit`` caps the ranked list only. See the module docstring.
    """
    report, _ = _build(
        store, starts_at, ends_at, depot_code=depot_code, category_code=category_code, limit=limit
    )
    return report


def depot_utilization_trend(
    store: Store,
    depot_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
) -> dict[str, Any]:
    """One depot's trend at fleet rank; unknown is ``depot_not_found``."""
    code = require_code(depot_code, field="depot_code")
    report, ranked = _build(store, starts_at, ends_at, category_code=category_code)
    entry = _pick_entry(
        {"depots": ranked},
        "depots",
        "depot_code",
        code,
        message=f"no depot with code {code!r}",
        error_code="depot_not_found",
    )
    return _single_entry(report, entries_key="depots", entry_key="depot", entry=entry)


depot_utilization_trend_rows = _scoped_rows_fn(
    "depot",
    "report must come from the depot trend",
    entry_fields=("depot_code", "rank", "direction", "band"),
    required_entry_keys=("depot_code",),
    required_period_keys=("month",),
)
