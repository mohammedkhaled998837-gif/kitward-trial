"""Cohort loading and exact arithmetic for category profitability.

The report module owns validation of the window shape, revenue
composition and row assembly; this module owns the per-category
accumulator and the asset, maintenance, booked-time and write-off
loading that fills it, plus the exact rounding helpers both sides
share. Behaviour is defined by
:mod:`kitward.category_profitability`.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from fractions import Fraction
from functools import partial

from kitward.errors import ValidationError
from kitward.scoped_trend_support import scoped_moment
from kitward.store import Store
from kitward.timeparse import parse_instant

Instant = datetime | str

UNATTRIBUTED = "unattributed"
MAX_LIMIT = 1000
MAX_LIFE_YEARS = 50
DAY_SECONDS = 86400
CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
RENTABLE = ("available", "maintenance")


moment = partial(scoped_moment, offset_name="a UTC offset")


def checked(value: int, *, field: str, low: int, high: int) -> int:
    # Hand-checked: an absurd digit count is refused unrendered, so it
    # never reaches Python's integer text conversion limit.
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be a whole number {low}-{high}", code="bad_int")
    return value


def round_half_up(value: Fraction) -> int:
    """An exact fraction as whole units, halves away from zero."""
    if value < 0:
        return -round_half_up(-value)
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


def two_decimals(value: Fraction) -> float:
    return round_half_up(value * 100) / 100


def percent(part: Fraction, total: Fraction) -> float | None:
    return None if total <= 0 else two_decimals(part * 100 / total)


def merged_seconds(intervals: list[tuple[datetime, datetime]]) -> int:
    """Total covered seconds, overlaps counted once."""
    total = 0
    current_start: datetime | None = None
    current_end: datetime | None = None
    for starts, ends in sorted(intervals):
        if current_start is None or current_end is None or starts > current_end:
            if current_start is not None and current_end is not None:
                total += int((current_end - current_start).total_seconds())
            current_start, current_end = starts, ends
        elif ends > current_end:
            current_end = ends
    if current_start is not None and current_end is not None:
        total += int((current_end - current_start).total_seconds())
    return total


def band(net: int, profit: int) -> str:
    if net <= 0:
        return "no_revenue"
    if profit < 0:
        return "loss_making"
    margin = Fraction(profit * 100, net)
    if margin >= 40:
        return "strong"
    if margin >= 20:
        return "healthy"
    return "thin"


class Category:
    """Exact accumulator for one category (or the unattributed row)."""

    __slots__ = (
        "asset_count",
        "booked_intervals",
        "capital_cents",
        "depreciation",
        "downtime_intervals",
        "exposure_seconds",
        "maintenance_cents",
        "maintenance_orders",
        "weighted_capital",
    )

    def __init__(self) -> None:
        self.asset_count = 0
        self.capital_cents = 0
        self.exposure_seconds = 0
        self.depreciation = Fraction(0)
        self.weighted_capital = Fraction(0)
        self.maintenance_cents = 0
        self.maintenance_orders = 0
        self.booked_intervals: dict[str, list[tuple[datetime, datetime]]] = {}
        self.downtime_intervals: dict[str, list[tuple[datetime, datetime]]] = {}

    @property
    def booked_seconds(self) -> int:
        return sum(merged_seconds(rows) for rows in self.booked_intervals.values())

    @property
    def downtime_seconds(self) -> int:
        return sum(merged_seconds(rows) for rows in self.downtime_intervals.values())


def load_buckets(
    store: Store,
    start: datetime,
    end: datetime,
    start_text: str,
    end_text: str,
    *,
    life: int,
    window_seconds: int,
    codes: Iterable[str],
) -> tuple[dict[str, Category], dict[str, int], int, int]:
    """Fill one accumulator per category for the window.

    Returns the buckets (seeded with ``codes``), the excluded-asset
    counters, and the window's write-off total and count.
    """
    buckets: dict[str, Category] = {code: Category() for code in codes}
    excluded = {"retired_lost_count": 0, "retired_lost_cents": 0, "not_in_service_count": 0}

    def bucket(code: str) -> Category:
        found = buckets.get(code)
        if found is None:
            found = buckets[code] = Category()
        return found

    asset_rows = store.fetch_all(
        "SELECT a.code AS asset_code, a.status AS status,"
        " a.replacement_cents AS replacement_cents, a.created_at AS created_at,"
        " cat.code AS category_code FROM assets a"
        " JOIN categories cat ON cat.id = a.category_id ORDER BY a.code",
        (),
    )
    for row in asset_rows:
        in_service = parse_instant(str(row["created_at"]), field="created_at")
        if in_service >= end:
            excluded["not_in_service_count"] += 1
            continue
        replacement = int(row["replacement_cents"])
        if str(row["status"]) not in RENTABLE:
            excluded["retired_lost_count"] += 1
            excluded["retired_lost_cents"] += replacement
            continue
        entry = bucket(str(row["category_code"]))
        exposure = int((end - max(in_service, start)).total_seconds())
        entry.asset_count += 1
        entry.capital_cents += replacement
        entry.exposure_seconds += exposure
        entry.depreciation += Fraction(replacement * exposure, life * 365 * DAY_SECONDS)
        entry.weighted_capital += Fraction(replacement * exposure, window_seconds)

    maintenance_rows = store.fetch_all(
        "SELECT a.code AS asset_code, cat.code AS category_code,"
        " mo.starts_at AS starts_at, mo.ends_at AS ends_at,"
        " mo.cost_cents AS cost_cents FROM maintenance_orders mo"
        " JOIN assets a ON a.id = mo.asset_id"
        " JOIN categories cat ON cat.id = a.category_id"
        " WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ?"
        " ORDER BY mo.starts_at, mo.id",
        (start_text, end_text),
    )
    for row in maintenance_rows:
        entry = bucket(str(row["category_code"]))
        entry.maintenance_cents += int(row["cost_cents"])
        entry.maintenance_orders += 1
        order_start = parse_instant(str(row["starts_at"]), field="starts_at")
        order_end = min(parse_instant(str(row["ends_at"]), field="ends_at"), end)
        if order_end > order_start:
            entry.downtime_intervals.setdefault(str(row["asset_code"]), []).append(
                (order_start, order_end)
            )

    booked_rows = store.fetch_all(
        "SELECT a.code AS asset_code, cat.code AS category_code,"
        " res.starts_at AS starts_at, res.ends_at AS ends_at"
        " FROM reservation_lines rl"
        " JOIN reservations res ON res.id = rl.reservation_id"
        " JOIN assets a ON a.id = rl.asset_id"
        " JOIN categories cat ON cat.id = a.category_id"
        " WHERE res.status IN ('confirmed', 'fulfilled')"
        " AND res.starts_at < ? AND res.ends_at > ?"
        " ORDER BY res.starts_at, a.code",
        (end_text, start_text),
    )
    for row in booked_rows:
        clip_start = max(parse_instant(str(row["starts_at"]), field="starts_at"), start)
        clip_end = min(parse_instant(str(row["ends_at"]), field="ends_at"), end)
        if clip_end > clip_start:
            bucket(str(row["category_code"])).booked_intervals.setdefault(
                str(row["asset_code"]), []
            ).append((clip_start, clip_end))

    writeoff_row = store.fetch_one(
        "SELECT COALESCE(SUM(amount_cents), 0) AS total_cents, COUNT(*) AS n"
        " FROM payments WHERE kind = 'writeoff'"
        " AND created_at >= ? AND created_at < ?",
        (start_text, end_text),
    )
    writeoffs = int(writeoff_row["total_cents"]) if writeoff_row else 0
    writeoff_count = int(writeoff_row["n"]) if writeoff_row else 0
    if writeoffs and UNATTRIBUTED not in buckets:
        buckets[UNATTRIBUTED] = Category()
    return buckets, excluded, writeoffs, writeoff_count
