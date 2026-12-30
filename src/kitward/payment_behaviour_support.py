"""Support layer for payment behaviour: boundary checks and figures.

Window and limit validation, exact two-decimal presentation,
calendar-month clipping, method mix, deposit-refund lag, cadence
bands and weekday rows, shared by the report assembly in
``payment_behaviour``.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as DAY
from kitward.timeparse import MAX_MONTHS as MAX_MONTHS
from kitward.timeparse import WEEKDAYS as WEEKDAYS
from kitward.timeparse import Instant as Instant
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import clipped_months, ordered_window
from kitward.trend_support import guarded_moment as moment
from kitward.trend_support import percent as percent

REGULAR_GAP_DAYS = 45
BANDS = ("regular", "sporadic", "occasional", "one_off", "no_payments")
# (name, minimum cents inclusive, maximum exclusive or None)
BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("under_50", 0, 5000),
    ("50_to_200", 5000, 20000),
    ("200_to_1000", 20000, 100000),
    ("over_1000", 100000, None),
)


def window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    return ordered_window(starts_at, ends_at, moment)


def two_decimals(value: Fraction) -> float:
    scaled = Decimal(value.numerator) / Decimal(value.denominator)
    return float(scaled.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def mean(total: int, count: int) -> float | None:
    if count <= 0:
        return None
    return two_decimals(Fraction(total, count))


def median_days(seconds: list[int]) -> float | None:
    if not seconds:
        return None
    ordered = sorted(seconds)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        exact = Fraction(ordered[middle], DAY)
    else:
        exact = Fraction(ordered[middle - 1] + ordered[middle], 2 * DAY)
    return two_decimals(exact)


def months(start: datetime, end: datetime) -> list[tuple[str, datetime, datetime]]:
    """UTC calendar months intersecting ``[start, end)``, clipped."""
    return clipped_months(
        start, end, max_months=MAX_MONTHS, limit_message=f"window spans over {MAX_MONTHS} months"
    )


def method(event: dict[str, Any]) -> str:
    return str(event["method"]).strip().lower() or "unspecified"


def methods(payments: list[dict[str, Any]], paid: int) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    cents: Counter[str] = Counter()
    for event in payments:
        counts[method(event)] += 1
        cents[method(event)] += int(event["amount_cents"])
    return [
        {
            "method": name,
            "count": counts[name],
            "cents": cents[name],
            "share_percent": percent(cents[name], paid),
        }
        for name in sorted(cents, key=lambda name: (-cents[name], name))
    ]


def lag_summary(events: list[dict[str, Any]]) -> tuple[dict[str, Any], Fraction | None]:
    """Deposit-refund lag after return; unmeasured without one.

    Also returns the exact mean lag in seconds, for decisions that
    must not ride on the rounded presentation figure.
    """
    lags: list[int] = []
    unmeasured = 0
    for event in events:
        if event["class"] != "deposit_refund":
            continue
        if event["returned_at"] is None:
            unmeasured += 1
        else:
            returned = parse_instant(str(event["returned_at"]))
            lags.append(int((event["instant"] - returned).total_seconds()))
    summary = {
        "measured_count": len(lags),
        "unmeasured_count": unmeasured,
        "mean_days": mean(sum(lags), len(lags) * DAY) if lags else None,
        "median_days": median_days(lags),
        "max_days": two_decimals(Fraction(max(lags), DAY)) if lags else None,
    }
    return summary, Fraction(sum(lags), len(lags)) if lags else None


def band(payment_count: int, median_gap_days: float | None) -> str:
    if payment_count < 3:
        return ("no_payments", "one_off", "occasional")[payment_count]
    if median_gap_days is not None and median_gap_days <= REGULAR_GAP_DAYS:
        return "regular"
    return "sporadic"


def weekday_rows(counts: Counter[int]) -> list[dict[str, Any]]:
    return [{"weekday": name, "count": counts[index]} for index, name in enumerate(WEEKDAYS)]
