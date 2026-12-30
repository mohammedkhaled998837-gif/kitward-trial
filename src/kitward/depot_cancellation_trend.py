"""Depot cancellation trend: is each depot losing more of its bookings?

The depot booking trend counts intake and the asset cancellation trend
reads the lost share per machine. This joins the two per depot: over
calendar months, what share of each depot's bookings -- counted in the
UTC month the reservation was created, whenever the hire falls --
ended cancelled or expired, and is that share rising or falling, with
released hire time and quoted value beside the rate. A booking belongs
to its first line's depot (depot code, then asset code), so depot
months sum to the fleet exactly; cross-depot hires count once, at the
first line's depot, and line-less bookings sit on an ``unattributed``
row shown only when one exists. Depot and category are current
register values; ``category_code`` narrows to bookings whose first
line is in it. Every reservation created in the half-open window
counts once, whatever its status, so lost (cancelled plus expired)
over all bookings has an honest denominator; drafts stay in it, shown
separately. Released seconds and lost quoted cents are the booking's
full hire length and quoted value, counted once at its depot.

Notice comes from the earliest ``reservation.cancelled`` audit row:
hire start less that instant, negative after the start; no audit row
is ``unknown_notice``, never an invented instant, and expired bookings
are not judged for notice. Short notice is under forty-eight hours.
Trend reads the monthly rate in percentage points over booked months
only -- a month with no bookings has no rate, never zero percent --
with an exact least-squares slope against calendar month index, so
gaps count: ``strong_worsening`` at five points a month, ``worsening``
at one, improvements mirrored, ``stable`` between, under three booked
months ``insufficient_data``, never booked ``no_bookings``. Halves and
momentum pool lost over bookings. Every depot appears zero-filled,
inactive included, with its register shape. Ten-year cap; ``limit``
caps the ranked list only. Read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_cancellation_trend import _LOST, DIRECTIONS, _total, _trend
from kitward.category_demand_trend import _percent
from kitward.depot_cancellation_trend_cohort import blank as _blank
from kitward.depot_cancellation_trend_cohort import cohort as _cohort
from kitward.depot_cancellation_trend_entry import depot_entries as _depot_entries
from kitward.depot_trend_report import depot_rate_report_fn, rate_totals_tail
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.trend_support import Instant as Instant

__all__ = [
    "Instant",
    "depot_cancellation_trend",
    "depot_cancellation_trend_report",
    "depot_cancellation_trend_rows",
]


def _entries(
    depots: Any,
    shapes: Any,
    cohort: Any,
    extra: Any,
    labels: Any,
    fleet_trend: Any,
    fleet_months: Any,
    segments: Any,
) -> list[dict[str, Any]]:
    return _depot_entries(shapes, cohort, labels, int(fleet_trend["lost"]))


def _month(_pos: int, fleet: dict[str, Any]) -> dict[str, Any]:
    return dict(
        bookings=int(fleet["bookings"]),
        lost=sum(int(fleet[s]) for s in _LOST),
        cancellation_rate_percent=_percent(
            sum(int(fleet[s]) for s in _LOST), int(fleet["bookings"])
        ),
        **_month_ints(fleet, ("released_seconds", "quoted_lost_cents")),
    )


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    entries, cohort, fleet_trend = ctx["entries"], ctx["cohort"], ctx["fleet_trend"]
    worst = ctx["worst"]
    return {
        "bookings": fleet_trend["bookings"],
        "lost": fleet_trend["lost"],
        "cancelled": _total(entries, "cancelled"),
        "expired": _total(entries, "expired"),
        "cancellation_rate_percent": fleet_trend["cancellation_rate_percent"],
        "released_seconds": _total(entries, "released_seconds"),
        "quoted_lost_cents": _total(entries, "quoted_lost_cents"),
        "unknown_notice": _total(entries, "unknown_notice"),
        **rate_totals_tail(
            ctx,
            with_key="depots_with_cancellations",
            with_count=sum(
                1 for e in entries if int(e["lost"]) > 0 and e["depot_code"] != "unattributed"
            ),
            unattributed_key="unattributed_bookings",
            unattributed_value=(
                _total(cohort["unattributed"], "bookings") if "unattributed" in cohort else 0
            ),
            slope_name="fleet_slope_points_per_month",
            highest_name="highest_rate_depot",
            highest_value=str(worst["depot_code"]) if worst else None,
            active_from_shapes=True,
        ),
    }


depot_cancellation_trend_report, depot_cancellation_trend, depot_cancellation_trend_rows = (
    depot_rate_report_fn(
        name="depot_cancellation_trend_report",
        doc="Cancellation trend per depot; read-only, zero-filled, ranked by lost.",
        blank=_blank,
        cohort_fn=_cohort,
        extra_fn=None,
        fleet_kwargs=dict(union_keys=("customers", "assets")),
        trend_fn=_trend,
        entries_fn=_entries,
        event_key="lost",
        directions=DIRECTIONS,
        head_extra={},
        month_fn=_month,
        totals_fn=_totals,
        single_map={"fleet_lost": "lost"},
        rows_message="report is not a depot cancellation trend report",
        rows_keys=(
            "label",
            "bookings",
            "cancelled",
            "expired",
            "lost",
            "cancellation_rate_percent",
            "released_days",
            "quoted_lost_cents",
            "short_notice",
            "unknown_notice",
            "customers",
            "assets",
            "lines",
        ),
    )
)
