"""Weekly kit utilization trend: whole-kit use rising or fading.

Each kit gets one row per complete UTC week (Monday to Monday,
half-open): component booked seconds against capacity, and
whole-kit, partial and idle seconds partitioning the week.
``as_of`` floors to its week's Monday, which ends the window.
Booked time is the merged, clipped overlap of ``confirmed`` and
``fulfilled`` lines; other statuses contribute nothing and overlaps
merge so no component exceeds 100 percent. Whole-kit seconds
intersect every component's stretches, any-component seconds union
them, partial is the difference. Reservation counts name bookings
overlapping the week including every/some components. Change is in
exact percentage points (weekly delta, last minus first,
least-squares slopes). Trend: ``improving`` at +1 point/week,
``declining`` at -1, ``stable`` between, ``insufficient_data`` for
one week or an empty kit. Percentages round half-up to two
decimals only for reporting. Membership is the current register;
retired/lost components count historically and set
``has_unrentable_component``. Totals are kit-seconds. Empty kits
report ``None`` and rank last. Nothing here writes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.kit_utilization_trend_entry import kit_entry as _kit_entry
from kitward.kit_utilization_trend_support import WEEK as _WEEK
from kitward.kit_utilization_trend_support import Instant
from kitward.kit_utilization_trend_support import checked_int as _checked_int
from kitward.kit_utilization_trend_support import direction as _direction
from kitward.kit_utilization_trend_support import instant as _instant
from kitward.kit_utilization_trend_support import merge as _merge
from kitward.kit_utilization_trend_support import present as _present
from kitward.kit_utilization_trend_support import slope as _slope
from kitward.scoped_trend_support import kit_register as _kit_register
from kitward.scoped_trend_support import pick_entry as _pick_entry
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import exact_percent as _percent
from kitward.validation import require_code

__all__ = [
    "Instant",
    "kit_utilization_trend",
    "kit_utilization_trend_report",
    "kit_utilization_trend_rows",
]


def kit_utilization_trend_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    weeks: int = 8,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked weekly kit trend; ``weeks`` 1-52, rank by slope then use."""
    week_count = _checked_int(weeks, field="weeks", minimum=1, maximum=52)
    checked_limit = (
        _checked_int(limit, field="limit", minimum=1, maximum=1000) if limit is not None else None
    )
    anchor = _instant(as_of, field="as_of") if as_of is not None else utc_now()
    try:
        monday = anchor - timedelta(days=anchor.weekday())
        window_end = monday.replace(hour=0, minute=0, second=0, microsecond=0)
        window_start = window_end - week_count * _WEEK
    except OverflowError as exc:
        raise ValidationError("as_of is too early for the weeks", code="bad_time") from exc
    week_starts = [window_start + index * _WEEK for index in range(week_count)]

    kits, kit_ids = _kit_register(store, kit_code)

    components_by_kit: dict[int, list[dict[str, Any]]] = {kit_id: [] for kit_id in kit_ids}
    component_ids: set[int] = set()
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.status AS status "
        "FROM kit_items ki JOIN assets a ON a.id = ki.asset_id ORDER BY ki.kit_id, a.code"
    ):
        if int(row["kit_id"]) in kit_ids:
            components_by_kit[int(row["kit_id"])].append(dict(row))
            component_ids.add(int(row["asset_id"]))

    raw: dict[int, list[tuple[datetime, datetime]]] = {}
    raw_lines: list[tuple[int, int, datetime, datetime]] = []
    bounds = (format_instant(window_start), format_instant(window_end))
    for row in store.fetch_all(
        "SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id, "
        "MAX(r.starts_at, ?) AS clipped_start, MIN(r.ends_at, ?) AS clipped_end "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ? "
        "ORDER BY rl.asset_id, clipped_start, clipped_end",
        (bounds[0], bounds[1], bounds[1], bounds[0]),
    ):
        asset_id = int(row["asset_id"])
        if asset_id not in component_ids:
            continue
        start, end = (
            parse_instant(str(row["clipped_start"])),
            parse_instant(str(row["clipped_end"])),
        )
        raw.setdefault(asset_id, []).append((start, end))
        raw_lines.append((int(row["reservation_id"]), asset_id, start, end))
    booked = {asset_id: _merge(stretches) for asset_id, stretches in raw.items()}

    entries = [
        _kit_entry(dict(kit), components_by_kit[int(kit["id"])], booked, raw_lines, week_starts)
        for kit in kits
    ]
    ranked = _rank_entries(
        [e for e in entries if e["_utilization"] is not None],
        lambda e: (
            e["_slope"] is None,
            -(e["_slope"] or Fraction(0)),
            -e["_utilization"],
            e["kit_code"],
        ),
    )
    ordered = ranked + [entry for entry in entries if entry["_utilization"] is None]

    def total(key: str) -> int:
        return sum(int(entry[key]) for entry in entries)

    def week_total(index: int, key: str) -> int:
        return sum(int(entry["weeks"][index][key]) for entry in entries)

    fleet_weeks: list[dict[str, Any]] = []
    fleet_percents: list[Fraction] = []
    previous: Fraction | None = None
    for index, week_start in enumerate(week_starts):
        booked_seconds = week_total(index, "component_booked_seconds")
        capacity = week_total(index, "component_capacity_seconds")
        percent = _percent(booked_seconds, capacity)
        if percent is not None:
            fleet_percents.append(percent)
        delta = percent - previous if percent is not None and previous is not None else None
        previous = percent
        fleet_weeks.append(
            {
                "week_start": format_instant(week_start),
                "week_end": format_instant(week_start + _WEEK),
                "component_booked_seconds": booked_seconds,
                "component_capacity_seconds": capacity,
                "utilization_percent": _present(percent),
                "delta_percentage_points": _present(delta),
                "direction": _direction(delta),
                "whole_kit_seconds": week_total(index, "whole_kit_seconds"),
                "partial_seconds": week_total(index, "partial_seconds"),
                "active_kits": sum(
                    1 for e in entries if e["weeks"][index]["any_component_seconds"] > 0
                ),
            }
        )
    total_booked = total("component_booked_seconds")
    total_capacity = total("component_capacity_seconds")
    totals = {
        "kit_count": len(entries),
        "empty_kit_count": sum(1 for e in entries if e["empty"]),
        "component_slots": total("component_count"),
        "distinct_component_assets": len(component_ids),
        "component_booked_seconds": total_booked,
        "component_capacity_seconds": total_capacity,
        "utilization_percent": _present(_percent(total_booked, total_capacity)),
        "whole_kit_seconds": total("whole_kit_seconds"),
        "partial_seconds": total("partial_seconds"),
        "first_week_percent": _present(fleet_percents[0]) if fleet_percents else None,
        "last_week_percent": _present(fleet_percents[-1]) if fleet_percents else None,
        "change_percentage_points": _present(
            fleet_percents[-1] - fleet_percents[0] if len(fleet_percents) >= 2 else None
        ),
        "slope_percentage_points_per_week": _present(_slope(fleet_percents)),
        **{
            f"{band}_kit_count": sum(1 for e in entries if e["trend"] == band)
            for band in ("improving", "stable", "declining", "insufficient_data")
        },
        "idle_latest_week_kit_count": sum(
            1
            for entry in entries
            if not entry["empty"] and entry["weeks"][-1]["any_component_seconds"] == 0
        ),
    }
    for entry in ordered:
        del entry["_slope"]
        del entry["_utilization"]
    shown, _truncated = _select_entries(
        ordered, code_key="kit_code", wanted=None, limit=checked_limit
    )
    return {
        "as_of": format_instant(anchor),
        "window_start": format_instant(window_start),
        "window_end": format_instant(window_end),
        "weeks": week_count,
        "kits": shown,
        "fleet_weeks": fleet_weeks,
        "totals": totals,
    }


def kit_utilization_trend(
    store: Store, kit_code: str, *, as_of: Instant | None = None, weeks: int = 8
) -> dict[str, Any]:
    """One kit's trend entry at fleet rank; unknown is ``kit_not_found``."""
    wanted = require_code(kit_code, field="kit_code")
    report = kit_utilization_trend_report(store, as_of=as_of, weeks=weeks)
    entry = _pick_entry(
        report,
        "kits",
        "kit_code",
        wanted,
        message=f"no kit with code {wanted!r}",
        error_code="kit_not_found",
    )
    return {
        "as_of": report["as_of"],
        "window_start": report["window_start"],
        "window_end": report["window_end"],
        "weeks_count": report["weeks"],
        **entry,
    }


_ROW_KEYS = [
    "week_start",
    "week_end",
    "component_booked_seconds",
    "component_capacity_seconds",
    "utilization_percent",
    "delta_percentage_points",
    "direction",
    "whole_kit_seconds",
    "whole_kit_percent",
    "any_component_seconds",
    "partial_seconds",
    "idle_seconds",
    "active_components",
    "reservation_lines",
    "whole_kit_reservations",
    "partial_reservations",
]
kit_utilization_trend_rows = _scoped_rows_fn(
    "kit",
    "report must come from kit_utilization_trend_report",
    _ROW_KEYS,
    entry_fields=("kit_code",),
    periods_key="weeks",
    required_entry_keys=("kit_code",),
    required_period_keys=_ROW_KEYS,
)
