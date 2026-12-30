"""Depot staffing: counter workload against the people on duty.

Throughput counts the work; this report turns it into the staffing
question: how many people does each depot need, and is the crew on
duty enough? Every counter task carries a standard handling time
(a checkout line twenty minutes, a delivery an hour, a maintenance
order two), so demand is the exact sum of tasks times minutes. The
defaults live in ``DEFAULT_HANDLING_MINUTES`` and the caller may
override any of them, because handling times are a fact about the
yard, not about a rental. Headcount lives with the caller the same
way, as depot code to staff on duty each operating day: a depot
absent from the mapping is unknown (``staff: None``, band
``unrated``), never invented as zero, while an explicit zero reads
``unstaffed`` when work arrived; naming a depot that does not
exist is a typed error. Attribution is by the asset's current home
depot, as in throughput: a cross-depot job counts once in each
depot it touched, so attributed demand can sum above the distinct
fleet demand beside the totals. Received transfers count in their
start window, out of the origin and into the destination.
Required staff is demand over what one person covers (operating
days times shift minutes times target utilisation, so nobody is
planned at one hundred percent), rounded up for the
recommendation; peak figures repeat that arithmetic on the
busiest UTC date and clock hour, because an average crew that
drowns every Monday is not staffed. Edge dates are partial when
the window starts or ends mid-day. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.depot_staffing_demand import DEFAULT_HANDLING_MINUTES, SECONDS_PER_DAY, Instant
from kitward.depot_staffing_demand import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.depot_staffing_demand import WEEKDAYS as _WEEKDAYS
from kitward.depot_staffing_demand import Demand as _Demand
from kitward.depot_staffing_demand import checked_int as _checked_int
from kitward.depot_staffing_demand import distinct_jobs as _distinct_jobs
from kitward.depot_staffing_demand import events as _events
from kitward.depot_staffing_demand import moment as _moment
from kitward.depot_staffing_demand import percent as _percent
from kitward.depot_staffing_demand import validate_handling as _validate_handling
from kitward.depot_staffing_demand import validate_staff as _validate_staff
from kitward.depot_staffing_entry import row as _row
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import rounded as _two_decimals
from kitward.validation import require_code

__all__ = [
    "DEFAULT_HANDLING_MINUTES",
    "Instant",
    "depot_staffing",
    "staffing_report",
    "staffing_rows",
]


def staffing_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    staff: Mapping[str, int] | None = None,
    *,
    target_utilization_percent: int = 75,
    shift_minutes: int = 480,
    handling_minutes: Mapping[str, int] | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot staffing for the half-open window. Read-only.

    Depots ``staff`` does not name are unrated, never assumed empty;
    ``depot_code``/``limit`` narrow the list after ranking, totals
    always cover every depot, fractional seconds are refused.
    """
    if limit is not None:
        _checked_int(limit, "limit", 1, 1000)
    _checked_int(target_utilization_percent, "target_utilization_percent", 1, 100)
    _checked_int(shift_minutes, "shift_minutes", 60, 1_440)
    start, end = _ordered_window(starts_at, ends_at, _moment)
    window_seconds = int((end - start).total_seconds())
    if window_seconds > _MAX_WINDOW_DAYS * SECONDS_PER_DAY:
        raise ValidationError(f"window must be at most {_MAX_WINDOW_DAYS} days", code="bad_window")
    window_days = Fraction(window_seconds, SECONDS_PER_DAY)
    start_text, end_text = format_instant(start), format_instant(end)
    depots = store.fetch_all("SELECT code AS depot_code, name, active FROM depots ORDER BY code")
    selected: str | None = None
    if depot_code is not None:
        selected = require_code(depot_code, field="depot_code")
        if selected not in {row["depot_code"] for row in depots}:
            raise NotFoundError(f"no depot with code {selected!r}", code="depot_not_found")
    headcounts = _validate_staff(store, staff)
    handling = _validate_handling(handling_minutes)
    per_depot: dict[str, _Demand] = {str(d["depot_code"]): _Demand() for d in depots}
    fleet = _Demand()
    for code, task, at in _events(store, start_text, end_text):
        per_depot[code].add(task, at, handling[task])
        fleet.add(task, at, handling[task])
    rows = [
        _row(
            depot,
            per_depot[str(depot["depot_code"])],
            handling,
            headcounts.get(str(depot["depot_code"])),
            window_days,
            shift_minutes,
            target_utilization_percent,
        )
        for depot in depots
    ]
    fleet_demand = fleet.demand_minutes(handling)
    for row in rows:
        row["demand_share_percent"] = _percent(Fraction(int(row["demand_minutes"])), fleet_demand)

    def rank_key(r: dict[str, Any]) -> tuple[int, Fraction, str]:
        utilisation = r["utilisation_percent"]
        return (
            -int(r["demand_minutes"]),
            -Fraction(str(utilisation)) if utilisation is not None else Fraction(1),
            str(r["depot_code"]),
        )

    ranked = sorted(rows, key=rank_key)
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position
    listed = [r for r in ranked if selected is None or r["depot_code"] == selected]
    if limit is not None:
        listed = listed[:limit]
    known = [r for r in rows if r["staff"] is not None]
    known_demand = sum(int(r["demand_minutes"]) for r in known)
    known_capacity = sum(
        (Fraction(int(r["staff"])) * window_days * shift_minutes for r in known), Fraction(0)
    )
    distinct_deliveries, distinct_collections = _distinct_jobs(store, start_text, end_text)
    # Lines, upkeep and inspections sit in one depot each, so their
    # attributed counts are already distinct; only jobs can double.
    distinct = dict(
        zip(
            (
                "distinct_checkout_lines",
                "distinct_return_lines",
                "distinct_deliveries_done",
                "distinct_collections_done",
                "distinct_maintenance_done",
                "distinct_inspections",
                "distinct_transfers",
            ),
            (
                fleet.counts["checkout_lines"],
                fleet.counts["return_lines"],
                distinct_deliveries,
                distinct_collections,
                fleet.counts["maintenance_done"],
                fleet.counts["inspections"],
                fleet.counts["transfers_in"],
            ),
            strict=True,
        )
    )
    distinct_demand = fleet_demand - (
        (fleet.counts["deliveries_done"] - distinct_deliveries) * handling["deliveries_done"]
        + (fleet.counts["collections_done"] - distinct_collections) * handling["collections_done"]
    )
    totals: dict[str, Any] = {
        "demand_minutes": fleet_demand,
        "counter_movements": sum(fleet.counts.values()),
        "demand_hours": _two_decimals(Fraction(fleet_demand, 60)),
        "demand_minutes_per_day": _two_decimals(Fraction(fleet_demand) / window_days),
        "recommended_staff": sum(int(r["recommended_staff"]) for r in rows),
        "staff_known_depots": len(known),
        "total_staff": sum(int(r["staff"]) for r in known),
        "known_staff_demand_minutes": known_demand,
        "known_staff_capacity_minutes": _two_decimals(known_capacity),
        "known_staff_utilisation_percent": _percent(Fraction(known_demand), known_capacity),
        "shortfall_staff": sum(int(r["shortfall_staff"] or 0) for r in known),
        "unstaffed_depots": sum(1 for r in rows if r["band"] == "unstaffed"),
        "overloaded_depots": sum(1 for r in rows if r["band"] == "overloaded"),
        "distinct_demand_minutes": distinct_demand,
    }
    totals.update(fleet.counts)
    totals.update(distinct)
    # Weekday occurrences among the UTC dates the window touches.
    occurrences = [0] * 7
    day = start.date()
    last = (end - timedelta(seconds=1)).date()
    while day <= last:
        occurrences[day.weekday()] += 1
        day += timedelta(days=1)
    by_weekday = [
        {
            "weekday": _WEEKDAYS[index],
            "occurrences": occurrences[index],
            "demand_minutes": fleet.by_weekday[index],
            "demand_share_percent": _percent(Fraction(fleet.by_weekday[index]), fleet_demand),
            "average_demand_minutes": (
                _two_decimals(Fraction(fleet.by_weekday[index], occurrences[index]))
                if occurrences[index] > 0
                else None
            ),
        }
        for index in range(7)
    ]
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "window_days": _two_decimals(window_days),
        "shift_minutes": shift_minutes,
        "target_utilization_percent": target_utilization_percent,
        "handling_minutes": handling,
        "depots": listed,
        "depot_count": len(depots),
        "rated_count": len(known),
        "unrated_count": len(depots) - len(known),
        "totals": totals,
        "by_weekday": by_weekday,
    }


def depot_staffing(
    store: Store,
    depot_code: str,
    starts_at: Instant,
    ends_at: Instant,
    staff: Mapping[str, int] | None = None,
    *,
    target_utilization_percent: int = 75,
    shift_minutes: int = 480,
    handling_minutes: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """One depot's staffing row, keeping its fleet rank and share."""
    code = require_code(depot_code, field="depot_code")
    options: dict[str, Any] = {
        "target_utilization_percent": target_utilization_percent,
        "shift_minutes": shift_minutes,
        "handling_minutes": handling_minutes,
        "depot_code": code,
    }
    report = staffing_report(store, starts_at, ends_at, staff, **options)
    keys = ("starts_at", "ends_at", "window_days", "totals", "by_weekday")
    return {**{key: report[key] for key in keys}, "depot": report["depots"][0]}


def staffing_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one scalar row per depot; reasons join into one cell."""
    depots = report.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row and "reasons" in row for row in depots
    ):
        raise ValidationError("staffing_rows needs a staffing_report result", code="bad_report")
    rows: list[dict[str, Any]] = []
    for row in depots:
        flat = dict(row)
        flat["reasons"] = ";".join(str(reason) for reason in flat.pop("reasons"))
        rows.append(flat)
    return rows
