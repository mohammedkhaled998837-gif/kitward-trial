"""Depot damage trend: is each depot's kit coming back damaged more often?

The asset damage trend reads the damaged share per machine and the
depot late trend reads late returns per depot. This joins the two
per depot: of the rentals returned in each UTC month, what share
came back with a positive damage charge for each depot, and is that
share rising or falling, with the money beside the rate. The cohort
is rentals whose ``returned_at`` falls in the half-open window,
whenever they were checked out. A rental belongs to its first
line's depot (depot code, then asset code), so depot months sum to
the fleet exactly; cross-depot hires count once, at the first
line's depot and at full value, and line-less rentals sit on an
``unattributed`` row shown only when one exists. Depot and category
are current register values; ``category_code`` narrows to rentals
whose first line is in it.

A return is ``damaged`` when its rental carries at least one
positive ``damage`` charge, whenever that charge was recorded --
the cohort reads the ledger as it stands now, so a charge booked
after the window for a return inside it still counts, and a later
credit shows beside the gross rather than erasing the incident.
Gross, credits (negative damage charges) and net stay apart, each
counted in full at the attributed depot. Damage already charged on
rentals still out at the window end is counted per depot beside
the trend -- open exposure, not history -- and never enters the
rate. Trend reads the monthly damage rate in percentage points
over returned months only -- a month with no returns has no rate,
never zero percent -- with an exact least-squares slope against
calendar month index, so gaps count: ``strong_worsening`` at five
points a month, ``worsening`` at one, improvements mirrored,
``stable`` between, under three returned months
``insufficient_data``, never returned ``no_returns``. Halves and
momentum pool damaged over returns. Every depot appears
zero-filled, inactive included, with its register shape. Ten-year
cap; ``limit`` caps the ranked list only. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _SEVERE_NET_CENTS, DIRECTIONS, _trend
from kitward.category_demand_trend import _percent
from kitward.depot_damage_trend_cohort import blank as _blank
from kitward.depot_damage_trend_cohort import cohort as _cohort
from kitward.depot_damage_trend_cohort import open_damage as _open_damage
from kitward.depot_damage_trend_entry import depot_entries as _depot_entries
from kitward.depot_trend_report import depot_rate_report_fn, rate_totals_tail
from kitward.scoped_trend_support import month_ints as _month_ints

__all__ = ["Instant", "depot_damage_trend", "depot_damage_trend_report", "depot_damage_trend_rows"]

Instant = datetime | str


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
    return _depot_entries(
        shapes,
        cohort,
        extra,
        labels,
        int(fleet_trend["damaged"]),
        _total(fleet_months, "net_cents"),
    )


def _month(_pos: int, fleet: dict[str, Any]) -> dict[str, Any]:
    return dict(
        **_month_ints(fleet, ("returns", "damaged")),
        damage_rate_percent=_percent(int(fleet["damaged"]), int(fleet["returns"])),
        **_month_ints(fleet, ("gross_cents", "credits_cents", "net_cents")),
    )


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    entries, cohort, fleet_trend = ctx["entries"], ctx["cohort"], ctx["fleet_trend"]
    worst = ctx["worst"]
    return {
        "returns": fleet_trend["returns"],
        "damaged": fleet_trend["damaged"],
        "clean": fleet_trend["clean"],
        "damage_rate_percent": fleet_trend["damage_rate_percent"],
        "charges": _total(entries, "charges"),
        "gross_cents": _total(entries, "gross_cents"),
        "credits_cents": _total(entries, "credits_cents"),
        "net_cents": _total(entries, "net_cents"),
        "severe": _total(entries, "severe"),
        "open_damaged": _total(entries, "open_damaged"),
        "open_net_cents": _total(entries, "open_net_cents"),
        **rate_totals_tail(
            ctx,
            with_key="depots_with_damage",
            with_count=sum(
                1 for e in entries if int(e["damaged"]) > 0 and e["depot_code"] != "unattributed"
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


depot_damage_trend_report, depot_damage_trend, depot_damage_trend_rows = depot_rate_report_fn(
    name="depot_damage_trend_report",
    doc="Damage trend per depot; read-only, zero-filled, ranked by damaged.",
    blank=_blank,
    cohort_fn=_cohort,
    extra_fn=_open_damage,
    fleet_kwargs=dict(union_keys=("customers", "assets"), max_keys=("max_net_cents",)),
    trend_fn=_trend,
    entries_fn=lambda depots, shapes, cohort, extra, labels, fleet_trend, fleet_months, segments: (
        _depot_entries(
            shapes,
            cohort,
            extra,
            labels,
            int(fleet_trend["damaged"]),
            _total(fleet_months, "net_cents"),
        )
    ),
    event_key="damaged",
    directions=DIRECTIONS,
    head_extra={"severe_net_cents": _SEVERE_NET_CENTS},
    month_fn=_month,
    totals_fn=_totals,
    single_map={"fleet_damaged": "damaged"},
    rows_message="report is not a depot damage trend report",
    rows_keys=(
        "label",
        "returns",
        "damaged",
        "clean",
        "damage_rate_percent",
        "charges",
        "gross_cents",
        "credits_cents",
        "net_cents",
        "max_net_cents",
        "severe",
        "customers",
        "assets",
        "lines",
    ),
)
