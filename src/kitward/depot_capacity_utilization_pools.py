"""Interval and pool arithmetic for depot capacity utilisation.

Presence intervals, absence loading and the exact asset-second pool
figures behind ``depot_capacity_utilization``: pooled peaks sweep
presence intervals, never sum cell peaks. Read-only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from kitward import depot_capacity, markers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded
from kitward.trend_support import threshold_band
from kitward.validation import require_code

Instant = datetime | str
Interval = tuple[datetime, datetime]
DAY = 86_400
RENTABLE = ("available", "maintenance")
BANDS = ("over_capacity", "critical", "high", "moderate", "low", "zero_limit", "unlimited")


def moment(value: Instant, *, field: str) -> datetime:
    if isinstance(value, str):
        if "." in value:
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        return markers.stored_moment(value, field=field)
    if not isinstance(value, datetime):
        # Never render the value: absurd digit counts crash formatting.
        raise ValidationError(f"{field} must be an aware datetime", code="bad_time")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValidationError(f"{field} must carry a UTC offset", code="bad_time")
    if value.microsecond:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return value.astimezone(timezone.utc)


def checked_limits(
    store: Store, limits: Mapping[str, Mapping[str, int]]
) -> dict[str, dict[str, int]]:
    """Validate limits without ever rendering an absurd value."""
    if isinstance(limits, Mapping):
        values = [
            limit
            for per_category in limits.values()
            if isinstance(per_category, Mapping)
            for limit in per_category.values()
        ]
        if any(isinstance(limit, bool) or not isinstance(limit, int) for limit in values):
            raise ValidationError("limits must be whole numbers", code="bad_limits")
        if any(limit < 0 or limit > 1_000_000_000 for limit in values):
            raise ValidationError("limit out of range", code="bad_limits")
    return depot_capacity.validate_limits(store, limits)


def days(seconds: int) -> float:
    return rounded(Fraction(seconds, DAY))


def require_registered(store: Store, table: str, code: str, *, field: str) -> str:
    cleaned = require_code(code, field=field)
    found = store.fetch_one(f"SELECT code FROM {table} WHERE code = ?", (cleaned,))  # noqa: S608
    if found is None:
        raise NotFoundError(
            f"no {field[:-5]} with code {cleaned!r}", code=f"{field[:-5]}_not_found"
        )
    return cleaned


def clip(interval: Interval, start: datetime, end: datetime) -> Interval | None:
    clipped = (max(interval[0], start), min(interval[1], end))
    return clipped if clipped[0] < clipped[1] else None


def clipped(source: dict[int, list[Interval]], asset_id: int, exposure: Interval) -> list[Interval]:
    return [
        part
        for interval in source.get(asset_id, [])
        if (part := clip(interval, exposure[0], exposure[1])) is not None
    ]


def subtract(exposure: Interval, absent: list[Interval]) -> list[Interval]:
    present: list[Interval] = []
    cursor = exposure[0]
    for start, end in absent:
        if cursor < start:
            present.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < exposure[1]:
        present.append((cursor, exposure[1]))
    return present


def sweep(
    intervals: list[Interval], start: datetime, end: datetime, limit: int | None
) -> tuple[int, int, datetime | None, int | None]:
    """Occupied seconds, peak, first peak instant, over-limit seconds."""
    events: dict[datetime, int] = {}
    for begin, finish in intervals:
        events[begin] = events.get(begin, 0) + 1
        events[finish] = events.get(finish, 0) - 1
    events.setdefault(end, 0)
    occupied = over = peak = current = 0
    peak_at: datetime | None = None
    cursor = start
    for instant in sorted(events):
        span = int((instant - cursor).total_seconds())
        occupied += current * span
        if limit is not None and current > limit:
            over += span
        cursor = instant
        current += events[instant]
        if current > peak:
            peak, peak_at = current, instant
    return occupied, peak, peak_at, (over if limit is not None else None)


def band(limit: int | None, peak: int) -> str:
    if limit is None:
        return "unlimited"
    if limit == 0:
        return "over_capacity" if peak > 0 else "zero_limit"
    exact = Fraction(peak * 100, limit)
    if exact > 100:
        return "over_capacity"
    floors = ((90, "critical"), (75, "high"), (50, "moderate"))
    return threshold_band(exact, floors, "low")


def pool(
    intervals: list[Interval],
    start: datetime,
    end: datetime,
    limit: int | None,
    asset_count: int,
    exposure_seconds: int,
    absent_seconds: int,
) -> dict[str, Any]:
    """One utilisation pool: a cell, a depot, a category or the fleet."""
    window = int((end - start).total_seconds())
    occupied, peak, peak_at, over = sweep(intervals, start, end, limit)
    capacity = None if limit is None else limit * window
    return {
        "limit": limit,
        "asset_count": asset_count,
        "exposure_seconds": exposure_seconds,
        "occupied_seconds": occupied,
        "occupied_days": days(occupied),
        "absent_seconds": absent_seconds,
        "capacity_asset_seconds": capacity,
        "average_occupancy": rounded(Fraction(occupied, window)),
        "peak_occupancy": peak,
        "peak_at": format_instant(peak_at) if peak_at is not None else None,
        "utilization_percent": None if capacity is None else percent(occupied, capacity),
        "peak_utilization_percent": None if not limit else percent(peak, limit),
        "over_limit_seconds": over,
        "over_limit_days": None if over is None else days(over),
        "headroom_asset_days": None if capacity is None else days(capacity - occupied),
        "band": band(limit, peak),
    }


def absences(
    store: Store, start: datetime, end: datetime
) -> tuple[dict[int, list[Interval]], dict[int, list[Interval]]]:
    """Out-on-hire and in-transit absence intervals per asset id."""

    def load(
        rows: list[Any], begin: str, finish: str, open_status: str | None
    ) -> dict[int, list[Interval]]:
        found: dict[int, list[Interval]] = {}
        for row in rows:
            begins = parse_instant(str(row[begin]), field=begin)
            finishes = (
                end
                if row[finish] is None or row["status"] == open_status
                else parse_instant(str(row[finish]), field=finish)
            )
            if (part := clip((begins, finishes), start, end)) is not None:
                found.setdefault(int(row["asset_id"]), []).append(part)
        return found

    hire = load(
        store.fetch_all(
            "SELECT rl.asset_id, r.checked_out_at, r.returned_at, r.status FROM rentals r "
            "JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id"
        ),
        "checked_out_at",
        "returned_at",
        None,
    )
    transit = load(
        store.fetch_all(
            "SELECT asset_id, starts_at, ends_at, status FROM transfers "
            "WHERE status IN ('in_transit', 'received')"
        ),
        "starts_at",
        "ends_at",
        "in_transit",
    )
    return hire, transit
