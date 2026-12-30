"""Demand forecast per category from reservation history.

The forecast answers a planning question: if recent demand continues,
how many assets of each category will a typical week need, and does the
rentable fleet cover that? It is read-only and deliberately simple, so
every number can be checked by hand from the weekly table it returns.

Weeks are calendar weeks in UTC, Monday 00:00 to the next Monday 00:00,
half-open. ``as_of`` is floored to the Monday of its own week: that
Monday ends the history window and starts the forecast horizon, so the
partial current week never pollutes the trailing average and the first
forecast week is the week already under way. The history is the
``trailing_weeks`` complete weeks before that Monday, oldest first.

Demand in a week is measured from ``confirmed`` and ``fulfilled``
reservation lines only; drafts, cancellations and expiries never held
an asset. Each line contributes its overlap with the week, clipped at
both edges, so a hire spanning two weeks counts in both and a hire
that only touches a week at an endpoint counts in neither. The weekly
figures are the overlapping line count, the clipped asset-days, and
the average assets demanded (asset-days divided by seven): the fleet
size that would have been busy on an average day of that week. A peak
day inside the week can need more than that average; this forecast
sizes the fleet for the typical day, not the busiest hour.

The forecast itself is a simple moving average plus trend. The
baseline is the mean of the weekly average-assets-demanded over the
trailing window. The trend is the least-squares slope of that same
series, in assets per week (zero when only one trailing week is
requested, since one point has no slope). Forecast week ``i``, counting
from one, expects ``max(0, baseline + trend * i)`` average assets
demanded; the floor keeps a falling series from forecasting negative
demand. There is no seasonality, no price effect and no knowledge of
demand that was turned away, because unmet demand leaves no reservation
behind. Treat the result as a planning signal, not a promise.

Shortage risk compares the highest forecast week (the peak) with the
rentable fleet: assets in the category whose status is ``available``
or ``maintenance``. Retired and lost assets are reported but never
counted as cover. The risk is ``shortage`` when the peak exceeds the
fleet, ``tight`` when it reaches 85 percent of the fleet, and ``ok``
otherwise. A category with no rentable fleet and any forecast demand
is a shortage; with no demand it is ``ok``.

All arithmetic is exact (fractions of clipped seconds) and only the
reported figures are rounded, half-up: asset-days and average assets
to four decimals, percentages to two. Instants may be aware datetimes
or ISO-8601 text with an explicit offset, as in :mod:`kitward.reports`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError
from kitward.store import Store, utc_now
from kitward.timeparse import aware_instant, format_instant, parse_instant
from kitward.trend_support import rounded_places as _rounded
from kitward.trend_support import slope_values as _slope
from kitward.validation import require_code, require_int

Instant = datetime | str

UTC = timezone.utc

_WEEK = timedelta(days=7)
_SECONDS_PER_WEEK = 7 * 24 * 60 * 60
_TIGHT_SHARE = Fraction(85, 100)


def _instant(value: Instant, *, field: str) -> datetime:
    return aware_instant(value, field=field, fractional="truncate")


def _risk(peak: Fraction, fleet_size: int) -> str:
    if peak > fleet_size:
        return "shortage"
    if fleet_size > 0 and peak >= _TIGHT_SHARE * fleet_size:
        return "tight"
    return "ok"


def demand_forecast(
    store: Store,
    *,
    as_of: Instant | None = None,
    trailing_weeks: int = 8,
    horizon_weeks: int = 4,
    category_code: str | None = None,
) -> dict[str, Any]:
    """Weekly demand history and forecast for every category.

    ``trailing_weeks`` complete weeks of history (1 to 52) feed a
    simple moving average and least-squares trend; ``horizon_weeks``
    forecast weeks (1 to 26) follow. ``category_code`` narrows the
    report to one category and must name a registered category. Every
    category appears even with no assets and no demand, so a missing
    row never has to be guessed at. See the module docstring for the
    week alignment, the demand measure and the risk thresholds.
    """
    trailing = require_int(trailing_weeks, field="trailing_weeks", minimum=1, maximum=52)
    horizon = require_int(horizon_weeks, field="horizon_weeks", minimum=1, maximum=26)
    anchor = _instant(as_of, field="as_of") if as_of is not None else utc_now()
    # Floor to Monday 00:00 UTC of the anchor's week.
    horizon_start = (anchor - timedelta(days=anchor.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    history_start = horizon_start - trailing * _WEEK
    week_starts = [history_start + index * _WEEK for index in range(trailing)]

    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    if category_code is not None:
        wanted = require_code(category_code, field="category_code")
        categories = [row for row in categories if row["code"] == wanted]
        if not categories:
            raise NotFoundError(f"no category with code {wanted!r}", code="category_not_found")

    fleet_rows = store.fetch_all(
        """
        SELECT category_id, status, COUNT(*) AS asset_count
        FROM assets
        GROUP BY category_id, status
        """
    )
    fleet: dict[int, dict[str, int]] = {}
    for row in fleet_rows:
        fleet.setdefault(int(row["category_id"]), {})[str(row["status"])] = int(row["asset_count"])

    # One set-based pass over the whole history window; each line is
    # clipped to the window here and split across its weeks in Python,
    # where the week boundaries are already known exactly.
    line_rows = store.fetch_all(
        """
        SELECT a.category_id AS category_id,
               MAX(r.starts_at, ?) AS clipped_start,
               MIN(r.ends_at, ?) AS clipped_end
        FROM reservation_lines rl
        JOIN reservations r ON r.id = rl.reservation_id
        JOIN assets a ON a.id = rl.asset_id
        WHERE r.status IN ('confirmed', 'fulfilled')
          AND r.starts_at < ?
          AND r.ends_at > ?
        """,
        (
            format_instant(history_start),
            format_instant(horizon_start),
            format_instant(horizon_start),
            format_instant(history_start),
        ),
    )
    # category_id -> per-week [line count, clipped seconds]
    demand: dict[int, list[list[int]]] = {}
    for row in line_rows:
        start = parse_instant(str(row["clipped_start"]))
        end = parse_instant(str(row["clipped_end"]))
        weeks = demand.setdefault(int(row["category_id"]), [[0, 0] for _ in range(trailing)])
        first = (start - history_start).days // 7
        last = (end - timedelta(seconds=1) - history_start).days // 7
        for index in range(first, last + 1):
            week_start = week_starts[index]
            overlap_start = max(start, week_start)
            overlap_end = min(end, week_start + _WEEK)
            seconds = int((overlap_end - overlap_start).total_seconds())
            if seconds > 0:
                weeks[index][0] += 1
                weeks[index][1] += seconds

    report_categories: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        weeks = demand.get(category_id, [[0, 0] for _ in range(trailing)])
        series = [Fraction(seconds, _SECONDS_PER_WEEK) for _lines, seconds in weeks]
        baseline = sum(series, Fraction(0)) / trailing
        trend = _slope(series)
        forecast = [max(Fraction(0), baseline + trend * step) for step in range(1, horizon + 1)]
        peak = max(forecast)
        statuses = fleet.get(category_id, {})
        available = statuses.get("available", 0)
        maintenance = statuses.get("maintenance", 0)
        fleet_size = available + maintenance
        report_categories.append(
            {
                "category_code": category["code"],
                "category_name": category["name"],
                "fleet_size": fleet_size,
                "available_assets": available,
                "maintenance_assets": maintenance,
                "retired_assets": statuses.get("retired", 0),
                "lost_assets": statuses.get("lost", 0),
                "history": [
                    {
                        "week_start": format_instant(week_starts[index]),
                        "week_end": format_instant(week_starts[index] + _WEEK),
                        "reservation_lines": weeks[index][0],
                        "asset_days": _rounded(Fraction(weeks[index][1], 24 * 60 * 60), "0.0001"),
                        "average_assets_demanded": _rounded(series[index], "0.0001"),
                    }
                    for index in range(trailing)
                ],
                "moving_average_assets": _rounded(baseline, "0.0001"),
                "trend_assets_per_week": _rounded(trend, "0.0001"),
                "historical_peak_assets": _rounded(max(series), "0.0001"),
                "forecast": [
                    {
                        "week_start": format_instant(horizon_start + index * _WEEK),
                        "week_end": format_instant(horizon_start + (index + 1) * _WEEK),
                        "forecast_average_assets": _rounded(forecast[index], "0.0001"),
                    }
                    for index in range(horizon)
                ],
                "forecast_peak_assets": _rounded(peak, "0.0001"),
                "shortfall_assets": _rounded(max(Fraction(0), peak - fleet_size), "0.0001"),
                "forecast_fleet_percent": (
                    _rounded(peak * 100 / fleet_size, "0.01") if fleet_size > 0 else None
                ),
                "shortage_risk": _risk(peak, fleet_size),
            }
        )

    return {
        "as_of": format_instant(anchor),
        "history_start": format_instant(history_start),
        "horizon_start": format_instant(horizon_start),
        "trailing_weeks": trailing,
        "horizon_weeks": horizon,
        "categories": report_categories,
    }
