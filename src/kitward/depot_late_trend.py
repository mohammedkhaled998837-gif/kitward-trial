"""Depot late trend: is each depot getting its kit back later?

The asset late trend reads the late share per machine and the depot
cancellation trend reads lost bookings per depot. This joins the two
per depot: of the rentals returned in each UTC month, what share
came back billably late for each depot, and is that share rising or
falling, with late days, raw overrun and money beside the rate. The
cohort is rentals whose ``returned_at`` falls in the half-open
window, whenever they were checked out or due. A rental belongs to
its first line's depot (depot code, then asset code), so depot
months sum to the fleet exactly; cross-depot hires count once, at
the first line's depot, and line-less rentals sit on an
``unattributed`` row shown only when one exists. Depot and category
are current register values; ``category_code`` narrows to rentals
whose first line is in it.

Two lateness figures stay apart, as in the asset report:
``late_seconds`` is the raw overrun past due, floored at zero;
``late_days`` is the billable figure the return path computes, whole
days past due plus the two-hour grace, rounded up. A return is
``late`` at one billable day or more, ``within_grace`` after due but
inside grace, ``early`` before due, ``on_time`` at or before due.
Expected cents are billable days times the summed snapshotted daily
rates of the rental's lines; charged cents are the ledger's ``late``
charges in full, so variance (charged less expected) is reported,
never explained away. Rentals still out past due at the window end
are counted per depot beside the trend -- the live chase list, not
history -- and never enter the rate. Trend reads the monthly late
rate in percentage points over returned months only -- a month with
no returns has no rate, never zero percent -- with an exact
least-squares slope against calendar month index, so gaps count:
``strong_worsening`` at five points a month, ``worsening`` at one,
improvements mirrored, ``stable`` between, under three returned
months ``insufficient_data``, never returned ``no_returns``. Halves
and momentum pool late over returns. Every depot appears
zero-filled, inactive included, with its register shape. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import DIRECTIONS, _trend
from kitward.category_demand_trend import _percent
from kitward.depot_late_trend_cohort import blank as _blank
from kitward.depot_late_trend_cohort import cohort as _cohort
from kitward.depot_late_trend_cohort import grouped as _grouped
from kitward.depot_late_trend_cohort import still_out as _still_out
from kitward.depot_late_trend_entry import depot_entries as _depot_entries
from kitward.depot_trend_report import depot_rate_report_fn, rate_totals_tail
from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.trend_support import Instant as Instant

__all__ = [
    "Instant",
    "_blank",
    "_cohort",
    "_grouped",
    "_still_out",
    "depot_late_trend",
    "depot_late_trend_report",
    "depot_late_trend_rows",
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
    return _depot_entries(shapes, cohort, extra, labels, int(fleet_trend["late"]))


def _month(_pos: int, fleet: dict[str, Any]) -> dict[str, Any]:
    return dict(
        **_month_ints(fleet, ("returns", "late")),
        late_rate_percent=_percent(int(fleet["late"]), int(fleet["returns"])),
        **_month_ints(fleet, ("late_days", "expected_cents", "charged_cents")),
    )


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    entries, cohort, fleet_trend = ctx["entries"], ctx["cohort"], ctx["fleet_trend"]
    worst = ctx["worst"]
    return {
        "returns": fleet_trend["returns"],
        "late": fleet_trend["late"],
        "within_grace": _total(entries, "within_grace"),
        "early": _total(entries, "early"),
        "on_time": _total(entries, "on_time"),
        "late_rate_percent": fleet_trend["late_rate_percent"],
        "late_days": _total(entries, "late_days"),
        "late_seconds": _total(entries, "late_seconds"),
        "expected_cents": _total(entries, "expected_cents"),
        "charged_cents": _total(entries, "charged_cents"),
        "variance_cents": _total(entries, "variance_cents"),
        "still_out_overdue": _total(entries, "still_out_overdue"),
        "still_out_billable": _total(entries, "still_out_billable"),
        **rate_totals_tail(
            ctx,
            with_key="depots_with_late",
            with_count=sum(
                1 for e in entries if int(e["late"]) > 0 and e["depot_code"] != "unattributed"
            ),
            unattributed_key="unattributed_returns",
            unattributed_value=(
                _total(cohort["unattributed"], "returns") if "unattributed" in cohort else 0
            ),
            slope_name="fleet_slope_points_per_month",
            highest_name="highest_rate_depot",
            highest_value=str(worst["depot_code"]) if worst else None,
        ),
    }


depot_late_trend_report, depot_late_trend, depot_late_trend_rows = depot_rate_report_fn(
    name="depot_late_trend_report",
    doc="Late trend per depot; read-only, zero-filled, ranked by late.",
    blank=_blank,
    cohort_fn=_cohort,
    extra_fn=_still_out,
    fleet_kwargs=dict(union_keys=("customers", "assets"), max_keys=("max_late_days",)),
    trend_fn=_trend,
    entries_fn=lambda depots, shapes, cohort, extra, labels, fleet_trend, fleet_months, segments: (
        _depot_entries(shapes, cohort, extra, labels, int(fleet_trend["late"]))
    ),
    event_key="late",
    directions=DIRECTIONS,
    head_extra={"grace_seconds": int(LATE_GRACE.total_seconds())},
    month_fn=_month,
    totals_fn=_totals,
    single_map={"fleet_late": "late"},
    rows_message="report is not a depot late trend report",
    rows_keys=(
        "label",
        "returns",
        "late",
        "within_grace",
        "early",
        "on_time",
        "late_rate_percent",
        "late_days",
        "late_seconds",
        "max_late_days",
        "expected_cents",
        "charged_cents",
        "customers",
        "assets",
        "lines",
    ),
)
