"""Working capital trend: monthly position and what moved it.

Read-only. Each calendar month in the window closes with the
operating snapshot from
:func:`kitward.working_capital.working_capital_report` judged at
that month-end (or at ``as_of`` for the current partial month), so
every closing figure reconciles cent-for-cent with the headline
report at the same instant. A past ``as_of`` therefore reproduces
that day's trend exactly; later rows are invisible.

Beside each closing snapshot sit the month's recorded flows, and
they explain the movement exactly. Net working capital is net
customer balance less net deposit custody, so for every month::

    change = billed net - settlements - deposits taken
             + deposit refunds

where settlements are cash payments plus write-offs less ordinary
refunds. Deposit money is custody, never settlement: taking a
deposit lowers net working capital because the till owes it back,
and refunding it raises the figure again. Purchase obligations
are absent, as in the snapshot trend, because received quantities
cannot be rewound to a past month-end.

Receivables days for a month are closing receivables times the
days in the (possibly partial) period over that month's net
billing -- a stock-over-flow average for that month, ``None``
when billing is not positive. Direction is the least-squares
slope of closing net working capital in cents per month, exact
fractions presented two decimals half-up; ``improving`` and
``deteriorating`` need a slope beyond one percent of mean
absolute net working capital per month, so a flat series on a
large base is honestly ``stable``. Money is exact integer cents.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_int_between as _checked_int
from kitward.trend_support import floor_percent as _percent
from kitward.working_capital_trend_cohort import flows as _flows
from kitward.working_capital_trend_cohort import snapshot as _snapshot
from kitward.working_capital_trend_support import SECOND as _SECOND
from kitward.working_capital_trend_support import Instant
from kitward.working_capital_trend_support import change_percent as _change_percent
from kitward.working_capital_trend_support import moment as _moment
from kitward.working_capital_trend_support import periods as _periods
from kitward.working_capital_trend_support import slope as _slope
from kitward.working_capital_trend_support import streaks as _streaks
from kitward.working_capital_trend_support import two_decimals as _two_decimals

__all__ = ["Instant", "working_capital_trend_report", "working_capital_trend_rows"]


def working_capital_trend_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    months: int = 12,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly working-capital trend ending at ``as_of``, read-only.

    ``months`` 1-36 calendar months, the last one partial when
    ``as_of`` is mid-month; ``limit`` 1-1000 caps the returned
    month list to the most recent months, totals cover all.
    Fractional/naive ``as_of`` is ``bad_time``; absurd counts are
    ``bad_int``, never rendered.
    """
    moment = _moment(as_of)
    months = _checked_int(months, field="months", minimum=1, maximum=36)
    if limit is not None:
        limit = _checked_int(limit, field="limit", minimum=1, maximum=1000)

    periods = _periods(moment, months)
    opening_instant = periods[0][0] - _SECOND
    previous = _snapshot(store, opening_instant)

    points: list[dict[str, Any]] = []
    for start, closing, complete in periods:
        totals = _snapshot(store, closing)
        flows = _flows(store, start - _SECOND, closing)
        nwc = int(totals["net_working_capital_cents"])
        previous_nwc = int(previous["net_working_capital_cents"])
        change = nwc - previous_nwc
        explained = (
            flows["billed_net_cents"]
            - flows["settlements_cents"]
            - flows["deposits_taken_cents"]
            + flows["deposit_refunds_cents"]
        )
        period_seconds = int((closing - start).total_seconds()) + 1
        billed_net = flows["billed_net_cents"]
        receivables = int(totals["receivables_cents"])
        points.append(
            {
                "month": f"{start.year:04d}-{start.month:02d}",
                "starts_at": format_instant(start),
                "as_of": format_instant(closing),
                "complete": complete,
                "period_days": _two_decimals(Fraction(period_seconds, 86400)),
                "opening_net_working_capital_cents": previous_nwc,
                "receivables_cents": receivables,
                "customer_credit_cents": int(totals["customer_credit_cents"]),
                "deposit_custody_held_cents": int(totals["deposit_custody_held_cents"]),
                "deposit_over_refunded_cents": int(totals["deposit_over_refunded_cents"]),
                "current_assets_cents": int(totals["current_assets_cents"]),
                "current_liabilities_cents": int(totals["current_liabilities_cents"]),
                "net_working_capital_cents": nwc,
                "current_ratio": totals["current_ratio"],
                "band": totals["band"],
                "change_cents": change,
                "change_percent": _change_percent(change, previous_nwc),
                "receivables_change_cents": receivables - int(previous["receivables_cents"]),
                "custody_change_cents": int(totals["net_deposit_custody_cents"])
                - int(previous["net_deposit_custody_cents"]),
                **flows,
                "explained_change_cents": explained,
                "unexplained_cents": change - explained,
                "collection_percent": _percent(flows["cash_payments_cents"], billed_net),
                "receivables_days": (
                    _two_decimals(Fraction(receivables * period_seconds, billed_net * 86400))
                    if billed_net > 0
                    else None
                ),
            }
        )
        previous = totals

    for index, point in enumerate(points):
        window = points[max(0, index - 2) : index + 1]
        point["moving_average_3m_cents"] = _two_decimals(
            Fraction(sum(entry["net_working_capital_cents"] for entry in window), len(window))
        )
        point["receivables_moving_average_3m_cents"] = _two_decimals(
            Fraction(sum(entry["receivables_cents"] for entry in window), len(window))
        )

    nwc_series = [point["net_working_capital_cents"] for point in points]
    changes = [point["change_cents"] for point in points]
    slope = _slope(nwc_series)
    mean_absolute = Fraction(sum(abs(value) for value in nwc_series), len(nwc_series))
    if slope is None or mean_absolute == 0:
        direction = "unrated" if slope is None else "stable"
    elif slope > mean_absolute / 100:
        direction = "improving"
    elif slope < -mean_absolute / 100:
        direction = "deteriorating"
    else:
        direction = "stable"
    best = max(points, key=lambda point: point["change_cents"])
    worst = min(points, key=lambda point: point["change_cents"])
    peak = max(points, key=lambda point: point["net_working_capital_cents"])
    trough = min(points, key=lambda point: point["net_working_capital_cents"])
    positive_streak, negative_streak = _streaks(changes)
    first_nwc = points[0]["opening_net_working_capital_cents"]
    last = points[-1]
    totals = {
        "month_count": len(points),
        "complete_month_count": sum(1 for point in points if point["complete"]),
        "opening_net_working_capital_cents": first_nwc,
        "closing_net_working_capital_cents": last["net_working_capital_cents"],
        "total_change_cents": last["net_working_capital_cents"] - first_nwc,
        "total_change_percent": _change_percent(
            last["net_working_capital_cents"] - first_nwc, first_nwc
        ),
        "average_monthly_change_cents": _two_decimals(Fraction(sum(changes), len(changes))),
        "slope_cents_per_month": None if slope is None else _two_decimals(slope),
        "direction": direction,
        "best_month": best["month"],
        "best_change_cents": best["change_cents"],
        "worst_month": worst["month"],
        "worst_change_cents": worst["change_cents"],
        "peak_month": peak["month"],
        "peak_net_working_capital_cents": peak["net_working_capital_cents"],
        "trough_month": trough["month"],
        "trough_net_working_capital_cents": trough["net_working_capital_cents"],
        "positive_change_months": sum(1 for change in changes if change > 0),
        "negative_change_months": sum(1 for change in changes if change < 0),
        "flat_months": sum(1 for change in changes if change == 0),
        "longest_positive_streak": positive_streak,
        "longest_negative_streak": negative_streak,
        "negative_nwc_months": sum(1 for value in nwc_series if value < 0),
        "ratio_below_one_months": sum(
            1
            for point in points
            if point["current_ratio"] is not None and point["current_ratio"] < 1
        ),
        "billed_net_cents": sum(point["billed_net_cents"] for point in points),
        "cash_payments_cents": sum(point["cash_payments_cents"] for point in points),
        "settlements_cents": sum(point["settlements_cents"] for point in points),
        "deposits_taken_cents": sum(point["deposits_taken_cents"] for point in points),
        "deposit_refunds_cents": sum(point["deposit_refunds_cents"] for point in points),
        "unexplained_cents": sum(point["unexplained_cents"] for point in points),
        "closing_receivables_cents": last["receivables_cents"],
        "closing_current_ratio": last["current_ratio"],
        "closing_band": last["band"],
    }
    listed = points if limit is None else points[-limit:]
    return {
        "as_of": format_instant(moment),
        "months": months,
        "opening_as_of": format_instant(opening_instant),
        "totals": totals,
        "points": listed,
        "point_count": len(points),
    }


def working_capital_trend_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a trend report to one row per listed month.

    Foreign mappings are refused ``bad_report``.
    """
    points = report.get("points") if isinstance(report, Mapping) else None
    if not isinstance(points, list) or any(not isinstance(point, Mapping) for point in points):
        raise ValidationError("not a working capital trend report", code="bad_report")
    required = ("month", "net_working_capital_cents", "change_cents", "billed_net_cents")
    if any(key not in point for point in points for key in required):
        raise ValidationError("not a working capital trend report", code="bad_report")
    return [
        {
            "month": point["month"],
            "as_of": point["as_of"],
            "complete": point["complete"],
            "receivables_cents": point["receivables_cents"],
            "deposit_custody_held_cents": point["deposit_custody_held_cents"],
            "current_assets_cents": point["current_assets_cents"],
            "current_liabilities_cents": point["current_liabilities_cents"],
            "net_working_capital_cents": point["net_working_capital_cents"],
            "current_ratio": point["current_ratio"],
            "change_cents": point["change_cents"],
            "billed_net_cents": point["billed_net_cents"],
            "cash_payments_cents": point["cash_payments_cents"],
            "settlements_cents": point["settlements_cents"],
            "deposits_taken_cents": point["deposits_taken_cents"],
            "deposit_refunds_cents": point["deposit_refunds_cents"],
            "receivables_days": point["receivables_days"],
        }
        for point in points
    ]
