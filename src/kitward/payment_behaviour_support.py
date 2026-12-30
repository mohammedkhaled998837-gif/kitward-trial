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

from kitward.errors import ValidationError
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import guarded_moment
from kitward.trend_support import percent as percent

Instant = datetime | str

DAY = 86400
MAX_MONTHS = 600
REGULAR_GAP_DAYS = 45
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
BANDS = ("regular", "sporadic", "occasional", "one_off", "no_payments")
# (name, minimum cents inclusive, maximum exclusive or None)
BUCKETS: tuple[tuple[str, int, int | None], ...] = (
    ("under_50", 0, 5000),
    ("50_to_200", 5000, 20000),
    ("200_to_1000", 20000, 100000),
    ("over_1000", 100000, None),
)


moment = guarded_moment


def window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    start = moment(starts_at, field="starts_at")
    end = moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    return start, end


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
    clipped: list[tuple[str, datetime, datetime]] = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cursor < end:
        if cursor.month == 12:
            following = cursor.replace(year=cursor.year + 1, month=1)
        else:
            following = cursor.replace(month=cursor.month + 1)
        clipped.append((cursor.strftime("%Y-%m"), max(cursor, start), min(following, end)))
        if len(clipped) > MAX_MONTHS:
            raise ValidationError(f"window spans over {MAX_MONTHS} months", code="bad_window")
        cursor = following
    return clipped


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


def lag_summary(
    events: list[dict[str, Any]],
) -> tuple[dict[str, Any], Fraction | None]:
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
