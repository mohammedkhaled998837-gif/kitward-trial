"""Daily demand forecast with weekday seasonality and Holt smoothing.

The weekly forecast in :mod:`kitward.forecast` sizes a category for a
typical week. This report answers the daily question instead: how
many asset-days will each coming day demand, which weekdays carry
that demand, how much of it is already committed on the books, and
how well would this same method have predicted the most recent week?
Read-only; every figure checks by hand from the daily table returned.

Days are UTC calendar days, half-open. ``as_of`` floors to its UTC
midnight: that day starts the horizon, and the ``history_days``
complete days before it are the history, so a partial today never
pollutes the fit. Demand on a day is the clipped asset-days of
``confirmed`` and ``fulfilled`` reservation lines overlapping it --
drafts, cancellations and expiries never held an asset, and a line
touching a day only at an endpoint contributes nothing to it.

Seasonality is an additive weekday effect: each weekday's mean daily
demand minus the overall mean, so the seven effects sum to zero over
a balanced history and a weekday that never rents forecasts lower
rather than being divided by a zero index. The deseasonalised series
(demand minus its weekday effect) feeds Holt's linear-trend
exponential smoothing with exact rational weights ``alpha_percent``
(level) and ``beta_percent`` (trend): the level starts at the first
deseasonalised day, the trend at the end-to-end slope, and each later
day updates level and trend in the standard way. Forecast day ``h``
expects ``max(0, level + trend * h + weekday effect)`` asset-days;
the floor keeps a falling series from forecasting negative demand.

Honesty figures sit beside the forecast. One-step residuals over the
history give mean absolute error, bias and root-mean-square error,
and the band around each forecast day is plus or minus that mean
absolute error (floored at zero below) -- a measured spread, not a
confidence interval. A backtest refits the whole method, seasonality
included, on the history without its last seven days and forecasts
those seven, reporting mean absolute error, mean absolute percentage
error over days that actually demanded something (``None`` when none
did) and bias, so a method that would have missed last week says so.

Committed demand is the same clipped asset-days measured over the
horizon from bookings already confirmed: ``unbooked`` is the part of
each forecast day not yet on the books, never below zero, and the
committed share is ``None`` when nothing is forecast. Peak forecast
against the rentable fleet (``available`` plus ``maintenance``;
retired and lost never cover) gives the risk: ``shortage`` above the
fleet, ``tight`` at 85 percent of it, else ``ok``; days whose
forecast alone exceeds the fleet are counted. Category and depot are
current register values, unmet demand leaves no reservation behind,
and there is no price or weather effect. Arithmetic is exact;
asset-days present half-up at four decimals, percents at two.
Fractional seconds are refused (second-precision store).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.demand_forecast_entry import category_entry as _category_entry
from kitward.demand_forecast_model import DAY as _DAY
from kitward.demand_forecast_model import SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.demand_forecast_model import Instant
from kitward.demand_forecast_model import checked as _checked
from kitward.demand_forecast_model import moment as _moment
from kitward.demand_forecast_model import percent as _percent
from kitward.demand_forecast_model import rounded as _rounded
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_demand_forecast",
    "demand_forecast_report",
    "demand_forecast_rows",
]


def _daily_seconds(
    store: Store,
    start: datetime,
    end: datetime,
    *,
    depot_id: int | None,
) -> dict[int, list[int]]:
    """Clipped demand seconds per category per day in ``[start, end)``."""
    days = (end - start).days
    rows = store.fetch_all(
        """
        SELECT a.category_id AS category_id, a.depot_id AS depot_id,
               MAX(r.starts_at, ?) AS clipped_start,
               MIN(r.ends_at, ?) AS clipped_end
        FROM reservation_lines rl
        JOIN reservations r ON r.id = rl.reservation_id
        JOIN assets a ON a.id = rl.asset_id
        WHERE r.status IN ('confirmed', 'fulfilled')
          AND r.starts_at < ?
          AND r.ends_at > ?
        """,
        (format_instant(start), format_instant(end), format_instant(end), format_instant(start)),
    )
    demand: dict[int, list[int]] = {}
    for row in rows:
        if depot_id is not None and int(row["depot_id"]) != depot_id:
            continue
        clipped_start = parse_instant(str(row["clipped_start"]))
        clipped_end = parse_instant(str(row["clipped_end"]))
        per_day = demand.setdefault(int(row["category_id"]), [0] * days)
        first = (clipped_start - start).days
        last = (clipped_end - timedelta(seconds=1) - start).days
        for index in range(first, last + 1):
            day_start = start + index * _DAY
            overlap = min(clipped_end, day_start + _DAY) - max(clipped_start, day_start)
            seconds = int(overlap.total_seconds())
            if seconds > 0:
                per_day[index] += seconds
    return demand


def demand_forecast_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    history_days: int = 56,
    horizon_days: int = 14,
    alpha_percent: int = 30,
    beta_percent: int = 10,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Daily demand forecast for every category, peak demand first.

    ``history_days`` complete days (14 to 365) fit weekday effects
    and Holt smoothing; ``horizon_days`` forecast days (1 to 60)
    follow. ``alpha_percent`` (1 to 100) and ``beta_percent`` (0 to
    100) are the exact smoothing weights. Filters must name
    registered records; a depot filter counts only assets homed
    there, for demand and fleet alike. ``limit`` (1 to 1000) caps
    the ranked category list only; totals cover every category in
    scope. See the module docstring for the method and its limits.
    """
    history = _checked(history_days, field="history_days", low=14, high=365)
    horizon = _checked(horizon_days, field="horizon_days", low=1, high=60)
    alpha = Fraction(_checked(alpha_percent, field="alpha_percent", low=1, high=100), 100)
    beta = Fraction(_checked(beta_percent, field="beta_percent", low=0, high=100), 100)
    cap = None if limit is None else _checked(limit, field="limit", low=1, high=1000)
    anchor = _moment(as_of, field="as_of") if as_of is not None else utc_now()
    horizon_start = anchor.replace(hour=0, minute=0, second=0, microsecond=0)
    history_start = horizon_start - history * _DAY
    history_weekdays = [(history_start + index * _DAY).weekday() for index in range(history)]

    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    if category_code is not None:
        wanted = require_code(category_code, field="category_code")
        categories = [row for row in categories if row["code"] == wanted]
        if not categories:
            raise NotFoundError(f"no category with code {wanted!r}", code="category_not_found")
    depot_id: int | None = None
    if depot_code is not None:
        wanted_depot = require_code(depot_code, field="depot_code")
        depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (wanted_depot,))
        if depot is None:
            raise NotFoundError(f"no depot with code {wanted_depot!r}", code="depot_not_found")
        depot_id = int(depot["id"])

    fleet: dict[int, dict[str, int]] = {}
    for row in store.fetch_all(
        "SELECT category_id, depot_id, status, COUNT(*) AS asset_count "
        "FROM assets GROUP BY category_id, depot_id, status"
    ):
        if depot_id is not None and int(row["depot_id"]) != depot_id:
            continue
        statuses = fleet.setdefault(int(row["category_id"]), {})
        statuses[str(row["status"])] = statuses.get(str(row["status"]), 0) + int(row["asset_count"])

    history_seconds = _daily_seconds(store, history_start, horizon_start, depot_id=depot_id)
    committed_seconds = _daily_seconds(
        store, horizon_start, horizon_start + horizon * _DAY, depot_id=depot_id
    )

    entries: list[dict[str, Any]] = []
    exact: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        series = [
            Fraction(seconds, _SECONDS_PER_DAY)
            for seconds in history_seconds.get(category_id, [0] * history)
        ]
        committed = [
            Fraction(seconds, _SECONDS_PER_DAY)
            for seconds in committed_seconds.get(category_id, [0] * horizon)
        ]
        entry, exact_entry = _category_entry(
            category,
            series=series,
            committed=committed,
            history_weekdays=history_weekdays,
            alpha=alpha,
            beta=beta,
            horizon_start=horizon_start,
            history=history,
            horizon=horizon,
            statuses=fleet.get(category_id, {}),
        )
        entries.append(entry)
        exact.append(exact_entry)

    order = sorted(
        range(len(entries)),
        key=lambda index: (-exact[index]["peak"], entries[index]["category_code"]),
    )
    ranked = [entries[index] for index in order]
    for rank, entry in enumerate(ranked, start=1):
        entry["rank"] = rank
    daily_forecast = [
        sum((item["forecast"][index] for item in exact), Fraction(0)) for index in range(horizon)
    ]
    totals = {
        "categories": len(entries),
        "fleet_size": sum(item["fleet_size"] for item in exact),
        "history_asset_days": _rounded(sum((item["history_total"] for item in exact), Fraction(0))),
        "forecast_total_asset_days": _rounded(sum(daily_forecast, Fraction(0))),
        "forecast_peak_asset_days": _rounded(
            max(daily_forecast) if daily_forecast else Fraction(0)
        ),
        "committed_total_asset_days": _rounded(
            sum((sum(item["committed"], Fraction(0)) for item in exact), Fraction(0))
        ),
        "unbooked_total_asset_days": _rounded(
            sum((sum(item["unbooked"], Fraction(0)) for item in exact), Fraction(0))
        ),
        "shortage_categories": sum(1 for item in exact if item["risk"] == "shortage"),
        "tight_categories": sum(1 for item in exact if item["risk"] == "tight"),
    }
    totals["committed_share_percent"] = _percent(
        sum((sum(item["committed"], Fraction(0)) for item in exact), Fraction(0)),
        sum(daily_forecast, Fraction(0)),
    )
    return {
        "as_of": format_instant(anchor),
        "history_start": format_instant(history_start),
        "horizon_start": format_instant(horizon_start),
        "history_days": history,
        "horizon_days": horizon,
        "alpha_percent": int(alpha * 100),
        "beta_percent": int(beta * 100),
        "categories": ranked[:cap] if cap is not None else ranked,
        "totals": totals,
    }


def category_demand_forecast(
    store: Store,
    category_code: str,
    *,
    as_of: Instant | None = None,
    history_days: int = 56,
    horizon_days: int = 14,
    alpha_percent: int = 30,
    beta_percent: int = 10,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """One category's forecast entry, keeping its fleet rank."""
    wanted = require_code(category_code, field="category_code")
    report = demand_forecast_report(
        store,
        as_of=as_of,
        history_days=history_days,
        horizon_days=horizon_days,
        alpha_percent=alpha_percent,
        beta_percent=beta_percent,
        depot_code=depot_code,
    )
    entries: list[dict[str, Any]] = report["categories"]
    for entry in entries:
        if entry["category_code"] == wanted:
            return entry
    raise NotFoundError(f"no category with code {wanted!r}", code="category_not_found")


def demand_forecast_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per category per forecast day.

    Refuses mappings that did not come from the report function, so a
    hand-built dict cannot be rendered as if it were measured.
    """
    categories = report.get("categories") if isinstance(report, Mapping) else None
    if not isinstance(categories, list) or not all(
        isinstance(entry, Mapping)
        and "category_code" in entry
        and isinstance(entry.get("forecast"), list)
        for entry in categories
    ):
        raise ValidationError("report is not a demand forecast report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in categories:
        for day in entry["forecast"]:
            rows.append(
                {
                    "category_code": entry["category_code"],
                    "rank": entry.get("rank"),
                    "fleet_size": entry["fleet_size"],
                    "shortage_risk": entry["shortage_risk"],
                    "date": day["date"],
                    "weekday": day["weekday"],
                    "forecast_asset_days": day["forecast_asset_days"],
                    "lower_asset_days": day["lower_asset_days"],
                    "upper_asset_days": day["upper_asset_days"],
                    "committed_asset_days": day["committed_asset_days"],
                    "unbooked_asset_days": day["unbooked_asset_days"],
                }
            )
    return rows
