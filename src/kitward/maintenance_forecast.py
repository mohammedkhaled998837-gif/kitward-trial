"""Upcoming maintenance forecast from service plans and meter trend.

One read-only report answering which preventive services fall due in
the next ``within_days`` (overdue ones included), when each is expected
to fall due, and what it is likely to cost. It complements
:func:`kitward.service_plans.due_plans`, which only reports plans
already due: here a plan whose meter interval will run out next week
at the asset's recent running rate appears before it bites.

Forecast rules, stated plainly because a projection is only as honest
as its inputs:

- The time due instant is the plan clock exactly as ``due_plans``
  computes it: ``last_done_at + interval_days``, the boundary itself
  counting as due. A due instant past the last representable one is
  ``None`` and never makes a plan forecastable by time.
- The meter due instant is projected from the meter log. The trend is
  the first-to-last reading inside ``[as_of - trend_window_days,
  as_of]``: hours gained over the elapsed time between those two
  readings. Fewer than two readings, readings at one instant, or a
  meter that did not move give no positive rate, and then no meter
  projection is invented -- ``meter_due_at`` is ``None`` and the row
  says why through ``trend_readings`` and
  ``trend_hours_per_day``. Hours advanced outside the log (a rental
  return, a completed service) move the current meter and so the
  remaining hours, but they do not enter the rate, because the log
  holds no timestamp for them. The projection rounds up to the next
  whole second, so it never promises the interval lasts longer than
  the arithmetic says. A plan already past its meter interval is due
  at ``as_of`` itself, not at some reconstructed crossing instant.
- ``forecast_due_at`` is the earlier of the two instants that exist;
  ``basis`` names which one binds (``time``, ``meter`` or ``both``
  when they coincide). A plan is listed when its forecast instant is
  at or before ``as_of + within_days``; plans forecast later are
  counted in ``beyond_horizon_count`` and plans with no forecastable
  instant at all in ``unforecastable_count``, so nothing active is
  silently dropped. Inactive plans never appear.
- Estimated cost comes from completed maintenance history, mean of
  ``done`` orders starting at or before ``as_of``, rounded half-up to
  whole cents. The sample narrows in documented steps: same asset
  and kind (kinds match case-insensitively, as in the maintenance
  cost report), then same kind across the fleet, then any kind on
  the asset. ``estimate_basis`` and ``estimate_samples`` say which
  step priced the row; with no history at all the estimate is
  ``None``, never a fabricated zero, and the row is counted in
  ``unknown_estimate_count`` instead of the money totals.
- A plan already covered by an open (scheduled or in-progress) order
  of the same kind -- the same covering rule generation uses -- is
  flagged with that order, and its estimate is kept out of
  ``estimated_uncovered_cents`` because the spend is already
  committed. Plans on retired or lost assets are listed with
  ``actionable`` false, mirroring ``due_plans``: the plan needs
  attention even though no order can be generated for it, and its
  estimate stays out of the uncovered total too.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.blocks import asset_by_code
from kitward.errors import ValidationError
from kitward.maintenance_forecast_support import Instant
from kitward.maintenance_forecast_support import checked_instant as _checked_instant
from kitward.maintenance_forecast_support import estimate as _estimate
from kitward.maintenance_forecast_support import trend as _trend
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

DEFAULT_WITHIN_DAYS = 30
DEFAULT_TREND_WINDOW_DAYS = 90

__all__ = [
    "DEFAULT_TREND_WINDOW_DAYS",
    "DEFAULT_WITHIN_DAYS",
    "Instant",
    "forecast_rows",
    "maintenance_forecast",
]


def maintenance_forecast(
    store: Store,
    *,
    as_of: Instant | None = None,
    within_days: int = DEFAULT_WITHIN_DAYS,
    trend_window_days: int = DEFAULT_TREND_WINDOW_DAYS,
    asset_code: str | None = None,
) -> dict[str, Any]:
    """Services forecast due at or before ``as_of + within_days``.

    Rows are soonest forecast first, then asset code and plan id.
    ``status`` is ``overdue`` when the forecast instant is before
    ``as_of``, ``due`` when it is exactly ``as_of`` (including a meter
    interval already run out), and ``upcoming`` otherwise;
    ``reasons`` names the intervals already elapsed, as in
    ``due_plans``. An unknown ``asset_code`` is ``asset_not_found``
    rather than an empty forecast. The report writes nothing.
    """
    moment = _checked_instant(as_of, field="as_of")
    within_days = require_int(within_days, field="within_days", minimum=0, maximum=3650)
    trend_window_days = require_int(
        trend_window_days, field="trend_window_days", minimum=1, maximum=3650
    )
    try:
        horizon = moment + timedelta(days=within_days)
    except OverflowError as exc:
        raise ValidationError(
            "forecast horizon runs past the last instant", code="bad_time"
        ) from exc
    asset_id = int(asset_by_code(store, asset_code)["id"]) if asset_code is not None else None

    plans = store.fetch_all(
        "SELECT p.id AS plan_id, p.asset_id AS asset_id, p.name AS name, "
        "p.interval_days AS interval_days, p.interval_meter AS interval_meter, "
        "p.last_done_at AS last_done_at, p.last_meter AS last_meter, "
        "a.code AS asset_code, a.status AS asset_status, "
        "a.meter_hours AS meter_hours, d.code AS depot_code "
        "FROM service_plans p JOIN assets a ON a.id = p.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE p.active = 1 AND (? IS NULL OR p.asset_id = ?) ORDER BY p.id",
        (asset_id, asset_id),
    )
    trend_start = moment - timedelta(days=trend_window_days)
    readings_by_asset: dict[int, list[dict[str, Any]]] = {}
    for row in store.fetch_all(
        "SELECT asset_id, meter_hours, recorded_at FROM meter_readings "
        "WHERE recorded_at >= ? AND recorded_at <= ? ORDER BY recorded_at, id",
        (format_instant(trend_start), format_instant(moment)),
    ):
        readings_by_asset.setdefault(int(row["asset_id"]), []).append(row)
    history = store.fetch_all(
        "SELECT asset_id, kind, cost_cents, starts_at FROM maintenance_orders "
        "WHERE status = 'done' AND starts_at <= ? ORDER BY starts_at, id",
        (format_instant(moment),),
    )
    covering: dict[tuple[int, str], dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT id, asset_id, kind, status, starts_at FROM maintenance_orders "
        "WHERE status IN ('scheduled', 'in_progress') ORDER BY starts_at, id"
    ):
        covering.setdefault((int(row["asset_id"]), str(row["kind"])), row)

    entries: list[dict[str, Any]] = []
    beyond_horizon = 0
    unforecastable = 0
    for plan in plans:
        try:
            time_due: datetime | None = parse_instant(str(plan["last_done_at"])) + timedelta(
                days=int(plan["interval_days"])
            )
        except OverflowError:
            time_due = None
        meter_since = int(plan["meter_hours"]) - int(plan["last_meter"])
        interval_meter = plan["interval_meter"]
        meter_remaining = int(interval_meter) - meter_since if interval_meter is not None else None
        readings = readings_by_asset.get(int(plan["asset_id"]), [])
        trend_readings, trend_hours, rate = _trend(readings)
        meter_due: datetime | None = None
        if meter_remaining is not None and meter_remaining <= 0:
            meter_due = moment
        elif meter_remaining is not None and rate is not None:
            seconds = Fraction(meter_remaining, 1) / rate
            whole = -(-seconds.numerator // seconds.denominator)
            try:
                meter_due = moment + timedelta(seconds=whole)
            except OverflowError:
                meter_due = None
        candidates = [due for due in (time_due, meter_due) if due is not None]
        if not candidates:
            unforecastable += 1
            continue
        forecast_due = min(candidates)
        if forecast_due > horizon:
            beyond_horizon += 1
            continue
        if time_due is not None and meter_due is not None and time_due == meter_due:
            basis = "both"
        elif meter_due is not None and forecast_due == meter_due:
            basis = "meter"
        else:
            basis = "time"
        reasons: list[str] = []
        if time_due is not None and time_due <= moment:
            reasons.append("time")
        if meter_remaining is not None and meter_remaining <= 0:
            reasons.append("meter")
        estimate, estimate_basis, samples, last_cost = _estimate(
            int(plan["asset_id"]), str(plan["name"]), history
        )
        order = covering.get((int(plan["asset_id"]), str(plan["name"])))
        actionable = str(plan["asset_status"]) not in ("retired", "lost")
        entries.append(
            {
                "plan_id": int(plan["plan_id"]),
                "asset_code": plan["asset_code"],
                "asset_status": plan["asset_status"],
                "depot_code": plan["depot_code"],
                "name": plan["name"],
                "interval_days": int(plan["interval_days"]),
                "interval_meter": (int(interval_meter) if interval_meter is not None else None),
                "last_done_at": plan["last_done_at"],
                "last_meter": int(plan["last_meter"]),
                "current_meter": int(plan["meter_hours"]),
                "meter_since": meter_since,
                "meter_remaining": meter_remaining,
                "time_due_at": format_instant(time_due) if time_due is not None else None,
                "meter_due_at": format_instant(meter_due) if meter_due is not None else None,
                "forecast_due_at": format_instant(forecast_due),
                "basis": basis,
                "status": (
                    "overdue"
                    if forecast_due < moment
                    else "due"
                    if forecast_due == moment
                    else "upcoming"
                ),
                "reasons": reasons,
                "days_until_due": (forecast_due - moment).days,
                "trend_readings": trend_readings,
                "trend_hours": trend_hours,
                "trend_hours_per_day": (
                    float(
                        (Decimal(rate.numerator * 86400) / Decimal(rate.denominator)).quantize(
                            Decimal("0.01"), ROUND_HALF_UP
                        )
                    )
                    if rate is not None
                    else None
                ),
                "estimated_cost_cents": estimate,
                "estimate_basis": estimate_basis,
                "estimate_samples": samples,
                "last_cost_cents": last_cost,
                "covering_order_id": int(order["id"]) if order is not None else None,
                "covering_order_status": order["status"] if order is not None else None,
                "actionable": actionable,
            }
        )
    entries.sort(
        key=lambda entry: (
            str(entry["forecast_due_at"]),
            str(entry["asset_code"]),
            int(entry["plan_id"]),
        )
    )

    def estimated(rows: list[dict[str, Any]]) -> int:
        return sum(
            int(row["estimated_cost_cents"])
            for row in rows
            if row["estimated_cost_cents"] is not None
        )

    uncovered = [row for row in entries if row["covering_order_id"] is None and row["actionable"]]
    by_depot: dict[str, dict[str, Any]] = {}
    for row in entries:
        depot = by_depot.setdefault(
            str(row["depot_code"]),
            {"depot_code": row["depot_code"], "count": 0, "estimated_cost_cents": 0},
        )
        depot["count"] += 1
        if row["estimated_cost_cents"] is not None:
            depot["estimated_cost_cents"] += int(row["estimated_cost_cents"])
    return {
        "as_of": format_instant(moment),
        "horizon_end": format_instant(horizon),
        "within_days": within_days,
        "trend_window_days": trend_window_days,
        "entries": entries,
        "count": len(entries),
        "overdue_count": sum(1 for row in entries if row["status"] == "overdue"),
        "due_count": sum(1 for row in entries if row["status"] == "due"),
        "upcoming_count": sum(1 for row in entries if row["status"] == "upcoming"),
        "covered_count": sum(1 for row in entries if row["covering_order_id"] is not None),
        "actionable_count": sum(1 for row in entries if row["actionable"]),
        "estimated_total_cents": estimated(entries),
        "estimated_uncovered_cents": estimated(uncovered),
        "unknown_estimate_count": sum(1 for row in entries if row["estimated_cost_cents"] is None),
        "beyond_horizon_count": beyond_horizon,
        "unforecastable_count": unforecastable,
        "by_depot": [by_depot[code] for code in sorted(by_depot)],
    }


def forecast_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a forecast to one row per entry for CSV/table output."""
    entries = report.get("entries")
    if not isinstance(entries, list) or not all(isinstance(row, Mapping) for row in entries):
        raise ValidationError("report is not a maintenance forecast", code="bad_report")
    return [
        {
            "forecast_due_at": row["forecast_due_at"],
            "asset_code": row["asset_code"],
            "depot_code": row["depot_code"],
            "name": row["name"],
            "status": row["status"],
            "basis": row["basis"],
            "meter_remaining": row["meter_remaining"],
            "trend_hours_per_day": row["trend_hours_per_day"],
            "estimated_cost_cents": row["estimated_cost_cents"],
            "estimate_basis": row["estimate_basis"],
            "covering_order_id": row["covering_order_id"],
            "actionable": row["actionable"],
        }
        for row in entries
    ]
