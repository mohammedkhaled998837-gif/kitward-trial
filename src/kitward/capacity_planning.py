"""Forward capacity plan by depot and category, week by week.

Where will the fleet be short, where surplus, and by when must extra
units be ordered? Weeks are UTC Monday-to-Monday, half-open;
``as_of`` floors to its Monday. Read-only. Supply is rentable assets
homed at a depot, moved by live transfers: origin until transfer
start, neither depot in transit, destination from its end; an
overdue live transfer counts at the destination and is flagged.
Scheduled/in-progress maintenance removes effective supply second
by second, merged per asset and only while counted at a depot, so
transit and maintenance never double-count downtime. Demand is
confirmed/fulfilled lines plus waiting waitlist entries, both
gross; drafts are not demand. Required fleet is the larger of peak
concurrent demand (touching hires are not concurrent) and the
smallest fleet keeping demand at or under target utilisation.
Shortfall is whole units, ``ceil(required - effective fleet)``;
surplus likewise, peak beside it because intra-week timing binds.
Purchase orders have no destination depot, so outstanding placed
units sit at category level from the week containing
``expected_at`` (overdue week one, undated never supply); category
shortfall is shown before and after them. Capital uses cell then
category average replacement cost, else ``None``. Current register
depot/category; exact arithmetic; fractional seconds refused.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.capacity_planning_loading import load as _load
from kitward.capacity_planning_support import RENTABLE as _RENTABLE
from kitward.capacity_planning_support import WEEK as _WEEK
from kitward.capacity_planning_support import WEEK_SECONDS as _WEEK_SECONDS
from kitward.capacity_planning_support import Instant
from kitward.capacity_planning_support import capital as _capital
from kitward.capacity_planning_support import ceiling as _ceil
from kitward.capacity_planning_support import checked as _checked
from kitward.capacity_planning_support import moment as _moment
from kitward.capacity_planning_support import orders as _orders
from kitward.capacity_planning_support import peak as _peak
from kitward.capacity_planning_support import percent as _percent
from kitward.capacity_planning_support import rounded as _rounded
from kitward.errors import ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant

__all__ = ["Instant", "capacity_planning_report", "capacity_rows", "cell_capacity"]


def capacity_planning_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    horizon_weeks: int = 12,
    target_utilization_percent: int = 70,
    lead_time_days: int = 14,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Weekly plan per cell; ``limit`` caps the cell list only."""
    horizon = _checked(horizon_weeks, field="horizon_weeks", low=1, high=52)
    target = _checked(
        target_utilization_percent, field="target_utilization_percent", low=1, high=100
    )
    lead = _checked(lead_time_days, field="lead_time_days", low=0, high=365)
    capped = None if limit is None else _checked(limit, field="limit", low=1, high=1000)
    anchor = _moment(as_of, field="as_of") if as_of is not None else utc_now()
    monday = anchor - timedelta(days=anchor.weekday())
    start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + horizon * _WEEK
    week_starts = [start + index * _WEEK for index in range(horizon)]
    data = _load(
        store,
        start=start,
        end=end,
        week_starts=week_starts,
        horizon=horizon,
        depot_code=depot_code,
        category_code=category_code,
    )
    depots, categories, assets = data.depots, data.categories, data.assets
    supply, effective = data.supply, data.effective
    committed, waitlisted = data.committed, data.waitlisted
    purchase, category_average = data.purchase, data.category_average
    overdue_transfers = data.overdue_transfers
    start_text, end_text = format_instant(start), format_instant(end)
    cells: list[dict[str, Any]] = []
    weekly_shortfall = {int(c["id"]): [0] * horizon for c in categories}
    weekly_required = {int(c["id"]): [0] * horizon for c in categories}
    for depot in depots:
        for category in categories:
            cell = (int(depot["id"]), int(category["id"]))
            if cell not in supply and cell not in committed and cell not in waitlisted:
                continue
            rentable = [
                a
                for a in assets
                if int(a["depot_id"]) == cell[0]
                and int(a["category_id"]) == cell[1]
                and a["status"] in _RENTABLE
            ]
            weeks: list[dict[str, Any]] = []
            for index, week_start in enumerate(week_starts):
                gross = supply.get(cell, [0] * horizon)[index]
                net = effective.get(cell, [0] * horizon)[index]
                booked = committed.get(cell, [[]] * horizon)[index]
                waiting = waitlisted.get(cell, [[]] * horizon)[index]
                booked_seconds = sum(int((b - a).total_seconds()) for a, b in booked)
                waiting_seconds = sum(int((b - a).total_seconds()) for a, b in waiting)
                demand = booked_seconds + waiting_seconds
                peak = _peak(booked + waiting)
                required = max(
                    peak,
                    _ceil(Fraction(demand * 100, _WEEK_SECONDS * target)) if demand else 0,
                )
                equivalent = Fraction(net, _WEEK_SECONDS)
                shortfall = max(0, _ceil(Fraction(required) - equivalent))
                surplus = max(0, int(equivalent - required))
                weekly_shortfall[cell[1]][index] += shortfall
                weekly_required[cell[1]][index] += required
                weeks.append(
                    {
                        "week_start": format_instant(week_start),
                        "maintenance_downtime_seconds": gross - net,
                        "effective_fleet": _rounded(equivalent),
                        "committed_seconds": booked_seconds,
                        "waitlist_seconds": waiting_seconds,
                        "demand_asset_days": _rounded(Fraction(demand, 86_400)),
                        "peak_concurrent_demand": peak,
                        "required_fleet": required,
                        "shortfall_units": shortfall,
                        "surplus_units": surplus,
                        "utilisation_percent": _percent(Fraction(demand), Fraction(net)),
                        "status": (
                            "shortfall"
                            if shortfall
                            else "idle"
                            if not demand
                            else "surplus"
                            if surplus
                            else "balanced"
                        ),
                    }
                )
            max_shortfall = max(w["shortfall_units"] for w in weeks)
            first_shortfall = next((w["week_start"] for w in weeks if w["shortfall_units"]), None)
            order_by = (
                None
                if first_shortfall is None
                else format_instant(parse_instant(first_shortfall) - lead * timedelta(days=1))
            )
            redeployable = min(w["surplus_units"] for w in weeks)
            average: Fraction | None = (
                Fraction(sum(int(a["replacement_cents"]) for a in rentable), len(rentable))
                if rentable
                else category_average[cell[1]]
            )
            cells.append(
                {
                    "depot_code": depot["code"],
                    "category_code": category["code"],
                    "current_fleet": len(rentable),
                    "weeks": weeks,
                    "max_shortfall_units": max_shortfall,
                    "first_shortfall_week_start": first_shortfall,
                    "order_by": order_by,
                    "order_overdue": order_by is not None and parse_instant(order_by) < anchor,
                    "estimated_capital_cents": (
                        None if average is None else _capital(max_shortfall, average)
                    ),
                    "redeployable_surplus_units": redeployable if not max_shortfall else 0,
                    "action": (
                        "acquire" if max_shortfall else "redeploy" if redeployable else "hold"
                    ),
                }
            )

    by_category: list[dict[str, Any]] = []
    for category in categories:
        category_id, code = int(category["id"]), str(category["code"])
        orders = purchase.get(category_id, _orders(horizon))
        cumulative, after = 0, []
        for index in range(horizon):
            cumulative += orders["by_week"][index]
            after.append(max(0, weekly_shortfall[category_id][index] - cumulative))
        mine = [c for c in cells if c["category_code"] == code]
        by_category.append(
            {
                "category_code": code,
                "current_fleet": sum(c["current_fleet"] for c in mine),
                "max_required_fleet": max(weekly_required[category_id], default=0),
                "max_shortfall_units": max(weekly_shortfall[category_id], default=0),
                "purchase_units_in_horizon": sum(orders["by_week"]),
                "purchase_units_overdue": orders["overdue"],
                "purchase_units_undated": orders["undated"],
                "purchase_units_after_horizon": orders["after_horizon"],
                "purchase_cost_cents": orders["cost_cents"],
                "max_shortfall_after_purchase_units": max(after, default=0),
            }
        )
    capital_unknown = any(
        c["estimated_capital_cents"] is None and c["max_shortfall_units"] for c in cells
    )
    totals = {
        "max_weekly_shortfall_units": max(
            (sum(weekly_shortfall[cid][i] for cid in weekly_shortfall) for i in range(horizon)),
            default=0,
        ),
        "recommended_additional_units": sum(c["max_shortfall_units"] for c in cells),
        "estimated_capital_cents": (
            None if capital_unknown else sum(c["estimated_capital_cents"] or 0 for c in cells)
        ),
        "redeployable_surplus_units": sum(c["redeployable_surplus_units"] for c in cells),
        "max_shortfall_after_purchase_units": sum(
            c["max_shortfall_after_purchase_units"] for c in by_category
        ),
        "overdue_transfers": overdue_transfers,
    }
    return {
        "as_of": format_instant(anchor),
        "horizon_start": start_text,
        "horizon_end": end_text,
        "cells": cells if capped is None else cells[:capped],
        "cells_truncated": capped is not None and len(cells) > capped,
        "by_category": by_category,
        "totals": totals,
    }


def cell_capacity(
    store: Store,
    depot_code: str,
    category_code: str,
    *,
    as_of: Instant | None = None,
    horizon_weeks: int = 12,
    target_utilization_percent: int = 70,
    lead_time_days: int = 14,
) -> dict[str, Any]:
    """One cell; a registered empty cell answers as a zero plan."""
    report = capacity_planning_report(
        store,
        as_of=as_of,
        horizon_weeks=horizon_weeks,
        target_utilization_percent=target_utilization_percent,
        lead_time_days=lead_time_days,
        depot_code=depot_code,
        category_code=category_code,
    )
    stamp = {key: report[key] for key in ("as_of", "horizon_start", "horizon_end")}
    if report["cells"]:
        return {**report["cells"][0], **stamp}
    return {
        "depot_code": depot_code,
        "category_code": category_code,
        "current_fleet": 0,
        "weeks": [],
        "max_shortfall_units": 0,
        "first_shortfall_week_start": None,
        "order_by": None,
        "order_overdue": False,
        "estimated_capital_cents": 0,
        "redeployable_surplus_units": 0,
        "action": "hold",
        **stamp,
    }


def capacity_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One scalar row per cell/week; foreign mappings refused."""
    cells = report.get("cells") if isinstance(report, Mapping) else None
    if not isinstance(cells, list):
        raise ValidationError("report is not a capacity plan", code="bad_report")
    keys = [
        "week_start",
        "effective_fleet",
        "demand_asset_days",
        "peak_concurrent_demand",
        "required_fleet",
        "shortfall_units",
        "surplus_units",
        "utilisation_percent",
        "status",
    ]
    rows: list[dict[str, Any]] = []
    for cell in cells:
        if not isinstance(cell, Mapping) or not isinstance(cell.get("weeks"), list):
            raise ValidationError("report is not a capacity plan", code="bad_report")
        for week in cell["weeks"]:
            if not isinstance(week, Mapping) or any(key not in week for key in keys):
                raise ValidationError("report is not a capacity plan", code="bad_report")
            row = {key: cell[key] for key in ("depot_code", "category_code", "current_fleet")}
            row.update({key: week[key] for key in keys})
            rows.append(row)
    return rows
