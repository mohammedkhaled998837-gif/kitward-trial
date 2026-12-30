"""Demand pattern support: boundary checks and bucket arithmetic.

The constants, instant validation, exact half-up presentation and
the reservation/line/asset-second/quoted bucket accumulator the
demand pattern report is built from. Shares and averages are exact
rationals rounded half-up to two decimals, ``None`` over a zero
denominator rather than an invented zero.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.store import Store
from kitward.timeparse import aware_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str

WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
# (name, lower bound seconds inclusive, upper bound seconds exclusive)
DURATION_BANDS = (
    ("under_1d", 0, 86400),
    ("1_to_3d", 86400, 3 * 86400),
    ("3_to_7d", 3 * 86400, 7 * 86400),
    ("7_to_14d", 7 * 86400, 14 * 86400),
    ("14_to_30d", 14 * 86400, 30 * 86400),
    ("over_30d", 30 * 86400, None),
)
BUSINESS_START_HOUR = 8
BUSINESS_END_HOUR = 18


def instant(value: Instant, *, field: str) -> datetime:
    """An aware instant; fractional seconds refused, never truncated."""
    return aware_instant(value, field=field, fractional="refuse")


def average(total: int, count: int) -> float | None:
    """Exact mean at two decimals; ``None`` when there is nothing."""
    if count <= 0:
        return None
    return rounded(Fraction(total, count))


class Bucket:
    """Reservation, line, asset-second and quoted accumulators."""

    def __init__(self) -> None:
        self.reservations = 0
        self.lines = 0
        self.asset_seconds = 0
        self.quoted_cents = 0

    def add(self, reservation: dict[str, Any]) -> None:
        lines = reservation["lines"]
        self.reservations += 1
        self.lines += len(lines)
        self.asset_seconds += int(reservation["duration_seconds"]) * len(lines)
        self.quoted_cents += sum(int(line["quoted_cents"]) for line in lines)

    def row(self, totals: Bucket) -> dict[str, Any]:
        return {
            "reservations": self.reservations,
            "reservation_share_percent": percent(self.reservations, totals.reservations),
            "lines": self.lines,
            "asset_seconds": self.asset_seconds,
            "asset_seconds_share_percent": percent(self.asset_seconds, totals.asset_seconds),
            "quoted_cents": self.quoted_cents,
            "quoted_share_percent": percent(self.quoted_cents, totals.quoted_cents),
        }


def band_name(duration_seconds: int) -> str:
    for name, lower, upper in DURATION_BANDS:
        if duration_seconds >= lower and (upper is None or duration_seconds < upper):
            return name
    raise AssertionError("duration bands cover every non-negative duration")


def peak(buckets: list[Bucket]) -> int | None:
    """Index of the busiest bucket by starts; ties to the earliest."""
    if not buckets or max(bucket.reservations for bucket in buckets) <= 0:
        return None
    return max(range(len(buckets)), key=lambda index: (buckets[index].reservations, -index))


def median(values: list[int]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[middle])
    return rounded(Fraction(ordered[middle - 1] + ordered[middle], 2))


def register_rows(
    store: Store,
    table: str,
    key: str,
    buckets: dict[str, Bucket],
    totals: Bucket,
) -> list[dict[str, Any]]:
    """Every registered category/depot, zero-filled, in code order."""
    rows = store.fetch_all(f"SELECT code FROM {table} ORDER BY code")  # noqa: S608 - fixed names
    return [
        {key: str(row["code"]), **buckets.get(str(row["code"]), Bucket()).row(totals)}
        for row in rows
    ]
