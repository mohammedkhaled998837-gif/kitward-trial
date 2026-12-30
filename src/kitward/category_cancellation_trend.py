"""Category cancellation trend: which kinds of kit lose their bookings?

The booking trend counts intake per category and the asset
cancellation trend reads the lost share per machine. This joins the
two per category: over calendar months, what share of each
category's bookings -- counted in the UTC month the reservation was
created, whenever the hire falls -- ended cancelled or expired, and
is that share rising or falling, with released hire time and quoted
value beside the rate. Every reservation created in the half-open
window counts once per category it touches, whatever its status, so
lost (cancelled plus expired) over all bookings has an honest
denominator; drafts stay in it, shown separately. A booking touching
two categories counts once in each and once in the fleet month;
line-less bookings are unattributed, never invented into a category.
Lost quoted cents split evenly across lines, remainder on the first
line by depot then asset code, the house split rule, and a category
collects its lines' shares. Released seconds are asset-seconds: the
full hire length per lost line, so categories sum to the fleet.

Notice comes from the earliest ``reservation.cancelled`` audit row:
hire start less that instant, negative after the start; no audit row
is ``unknown_notice``, never an invented instant, and expired
bookings are not judged for notice. Short notice is under
forty-eight hours. Trend reads the monthly rate in percentage
points over booked months only -- a month with no bookings has no
rate, never zero percent -- with an exact least-squares slope
against calendar month index, so gaps count: ``strong_worsening``
at five points a month, ``worsening`` at one, improvements mirrored,
``stable`` between, under three booked months
``insufficient_data``, never booked ``no_bookings``. Halves and
momentum pool lost over bookings. Every category appears
zero-filled; category/depot are current register values and the
depot filter narrows to bookings with a line homed there.
Ten-year cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import DIRECTIONS, _trend
from kitward.category_cancellation_trend_cohort import LOST as _LOST
from kitward.category_cancellation_trend_cohort import STATUSES as _STATUSES
from kitward.category_cancellation_trend_cohort import blank_month as _blank_month
from kitward.category_cancellation_trend_cohort import collect as _collect
from kitward.category_demand_trend import (
    MONTH_NAMES,
    _checked_limit,
    _full_month_seconds,
    _percent,
    _rounded,
)
from kitward.scoped_trend_support import depot_filter as _depot_filter
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import finish_exact as _finish_exact
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import rate_window as _rate_window
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import flags

Instant = datetime | str

__all__ = [
    "Instant",
    "category_cancellation_trend",
    "category_cancellation_trend_report",
    "category_cancellation_trend_rows",
]


def _total(months: list[dict[str, Any]], key: str) -> int:
    return sum(int(month[key]) for month in months)


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one category's cancellation figures."""
    direction = str(entry["direction"])
    if direction == "no_bookings":
        return ["no_bookings"]
    rate = entry["_exact_rate"]
    known = int(entry["notice_known"])
    checks = [
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(entry["lost"]) == 0, "no_cancellations"),
        (rate is not None and rate >= 25 and int(entry["bookings"]) >= 4, "high_cancellation"),
        (known > 0 and int(entry["short_notice"]) * 2 > known, "short_notice"),
        (int(entry["unknown_notice"]) > 0, "unknown_notice"),
        (int(entry["draft"]) > 0 and int(entry["lost"]) == 0, "drafts_only"),
    ]
    return flags(checks)


def category_cancellation_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Cancellation trend per category; read-only, zero-filled, ranked by lost."""
    starts, ends, segments, month_index, exposure, labels = _rate_window(starts_at, ends_at)
    depot = _depot_filter(store, depot_code)
    cap = _checked_limit(limit)
    by_category, fleet, unattributed = _collect(store, starts, ends, month_index, depot)
    attributed_lost = sum(
        sum(int(month[s]) for s in _LOST) for months in by_category.values() for month in months
    )
    fleet_trend = _trend(fleet, labels)
    register = store.fetch_all(
        "SELECT categories.code AS code, COUNT(assets.id) AS assets FROM categories "
        "LEFT JOIN assets ON assets.category_id = categories.id "
        "GROUP BY categories.code ORDER BY categories.code"
    )
    entries: list[dict[str, Any]] = []
    for row in register:
        code = str(row["code"])
        months = by_category.get(code, [_blank_month() for _ in segments])
        trend = _trend(months, labels)
        released, known = _total(months, "released_seconds"), _total(months, "notice_known")
        entry: dict[str, Any] = {
            "category_code": code,
            "assets": int(row["assets"]),
            "months_touched": len(segments),
        }
        entry.update({status: _total(months, status) for status in _STATUSES})
        entry.update(
            share_of_lost_percent=_percent(trend["lost"], attributed_lost),
            lines=_total(months, "lines"),
            released_seconds=released,
            released_days=_rounded(Fraction(released, 86400), "0.0001"),
            quoted_lost_cents=_total(months, "quoted_lost_cents"),
            notice_known=known,
            short_notice=_total(months, "short_notice"),
            unknown_notice=_total(months, "unknown_notice"),
            average_notice_days=(
                _rounded(Fraction(_total(months, "notice_seconds"), known * 86400), "0.0001")
                if known
                else None
            ),
            customers=len(set().union(*(month["customers"] for month in months))),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], ("bookings", "lines")),
                **_month_ints(months[pos], _STATUSES),
                "lost": sum(int(months[pos][s]) for s in _LOST),
                "cancellation_rate_percent": _percent(
                    sum(int(months[pos][s]) for s in _LOST), int(months[pos]["bookings"])
                ),
                "released_days": _rounded(
                    Fraction(int(months[pos]["released_seconds"]), 86400), "0.0001"
                ),
                **_month_ints(months[pos], ("quoted_lost_cents", "short_notice", "unknown_notice")),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(segments))
        ]
        entry["reasons"] = _reasons(entry)
        entries.append(entry)
    entries.sort(
        key=lambda entry: (-int(entry["lost"]), -int(entry["bookings"]), entry["category_code"])
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
    fastest, worst = _finish_exact(
        entries, slope_key="_exact_slope", rate_key="_exact_rate", event_key="lost"
    )
    direction_counts = _direction_counts(entries, DIRECTIONS)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "depot_code": depot,
        "months": [
            {
                "year": year,
                "month": month,
                "name": MONTH_NAMES[month - 1],
                "label": labels[pos],
                "exposure_seconds": exposure[pos],
                "complete": exposure[pos] == _full_month_seconds(year, month),
                "bookings": int(fleet[pos]["bookings"]),
                "lost": sum(int(fleet[pos][s]) for s in _LOST),
                "cancellation_rate_percent": _percent(
                    sum(int(fleet[pos][s]) for s in _LOST), int(fleet[pos]["bookings"])
                ),
                **_month_ints(fleet[pos], ("released_seconds", "quoted_lost_cents")),
                "unattributed_bookings": int(unattributed[pos]["bookings"]),
                "unattributed_lost": sum(int(unattributed[pos][s]) for s in _LOST),
            }
            for pos, (year, month, _) in enumerate(segments)
        ],
        "categories": entries[:cap] if cap is not None else entries,
        "totals": {
            "bookings": fleet_trend["bookings"],
            "attributed_bookings": sum(int(e["bookings"]) for e in entries),
            "unattributed_bookings": _total(unattributed, "bookings"),
            "unattributed_lost": _total(unattributed, "cancelled")
            + _total(unattributed, "expired"),
            "unattributed_quoted_lost_cents": _total(unattributed, "quoted_lost_cents"),
            "lost": fleet_trend["lost"],
            "cancelled": _total(fleet, "cancelled"),
            "expired": _total(fleet, "expired"),
            "cancellation_rate_percent": fleet_trend["cancellation_rate_percent"],
            "released_seconds": _total(fleet, "released_seconds"),
            "quoted_lost_cents": _total(fleet, "quoted_lost_cents"),
            "quoted_lost_share_cents": sum(int(e["quoted_lost_cents"]) for e in entries),
            "unknown_notice": _total(fleet, "unknown_notice"),
            "months_touched": len(segments),
            "complete_months": sum(
                1
                for pos, (year, month, _) in enumerate(segments)
                if exposure[pos] == _full_month_seconds(year, month)
            ),
            "categories": len(entries),
            "categories_with_cancellations": sum(1 for e in entries if int(e["lost"]) > 0),
            "fleet_direction": fleet_trend["direction"],
            "fleet_slope_points_per_month": fleet_trend["slope_points_per_month"],
            "direction_counts": direction_counts,
            "fastest_worsening_category": str(fastest["category_code"]) if fastest else None,
            "highest_rate_category": str(worst["category_code"]) if worst else None,
        },
    }


category_cancellation_trend = _rate_single_fn(
    category_cancellation_trend_report,
    {"fleet_lost": "lost"},
    head=("depot_code",),
    pick=True,
    exists=True,
)


category_cancellation_trend_rows = _scoped_rows_fn(
    "category",
    "report is not a category cancellation trend report",
    (
        "label",
        "bookings",
        "lines",
        "cancelled",
        "expired",
        "lost",
        "cancellation_rate_percent",
        "released_days",
        "quoted_lost_cents",
        "short_notice",
        "unknown_notice",
        "customers",
    ),
    entries_key="categories",
)
