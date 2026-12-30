"""Loading layer for the seasonality report.

Month and weekday bucket accumulators plus the queries that fill
them: merged booked intervals per asset clipped to the window, and
net charges attributed whole to their creation bucket, split evenly
across a rental's lines when a category or depot filter applies.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def day_segments(starts: datetime, ends: datetime) -> list[tuple[datetime, int]]:
    """Split ``[starts, ends)`` at UTC midnights: (day start, seconds)."""
    segments: list[tuple[datetime, int]] = []
    cursor = starts
    while cursor < ends:
        midnight = (cursor + timedelta(days=1)).replace(hour=0, minute=0, second=0)
        segment_end = min(midnight, ends)
        segments.append((cursor, int((segment_end - cursor).total_seconds())))
        cursor = segment_end
    return segments


class Buckets:
    """Month and weekday accumulators for booked seconds and revenue."""

    def __init__(self) -> None:
        self.month_booked = [0] * 12
        self.month_revenue = [0] * 12
        self.month_exposure = [0] * 12
        self.weekday_booked = [0] * 7
        self.weekday_revenue = [0] * 7
        self.weekday_exposure = [0] * 7

    def add_booked(self, starts: datetime, ends: datetime) -> None:
        for day, seconds in day_segments(starts, ends):
            self.month_booked[day.month - 1] += seconds
            self.weekday_booked[day.weekday()] += seconds

    def add_revenue(self, moment: datetime, cents: int) -> None:
        self.month_revenue[moment.month - 1] += cents
        self.weekday_revenue[moment.weekday()] += cents

    def add_exposure(self, starts: datetime, ends: datetime) -> None:
        for day, seconds in day_segments(starts, ends):
            self.month_exposure[day.month - 1] += seconds
            self.weekday_exposure[day.weekday()] += seconds


def reservation_window_rows(
    store: Store,
    starts: datetime,
    ends: datetime,
    category: str | None,
    depot: str | None,
    *,
    select: str,
    order: str = "",
) -> list[dict[str, Any]]:
    """Confirmed/fulfilled reservation lines overlapping the window.

    ``select`` and ``order`` are internal constants naming the columns
    and ordering each report needs; every value stays bound.
    """
    return store.fetch_all(
        f"SELECT {select} "  # noqa: S608
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at < ? AND reservations.ends_at > ? "
        "AND (? IS NULL OR categories.code = ?) "
        "AND (? IS NULL OR depots.code = ?)"
        f"{order}",
        (format_instant(ends), format_instant(starts), category, category, depot, depot),
    )


def booked_intervals(
    store: Store, starts: datetime, ends: datetime, category: str | None, depot: str | None
) -> list[tuple[datetime, datetime]]:
    """Merged booked intervals per asset, clipped to the window."""
    rows = reservation_window_rows(
        store,
        starts,
        ends,
        category,
        depot,
        select=(
            "lines.asset_id AS asset_id, reservations.starts_at AS starts_at, "
            "reservations.ends_at AS ends_at"
        ),
        order=" ORDER BY lines.asset_id, reservations.starts_at",
    )
    merged: list[tuple[datetime, datetime]] = []
    current_asset: int | None = None
    current: tuple[datetime, datetime] | None = None
    for row in rows:
        asset_id = int(row["asset_id"])
        interval = (
            max(parse_instant(str(row["starts_at"])), starts),
            min(parse_instant(str(row["ends_at"])), ends),
        )
        if interval[0] >= interval[1]:
            continue
        if current is not None and asset_id == current_asset and interval[0] <= current[1]:
            current = (current[0], max(current[1], interval[1]))
        else:
            if current is not None:
                merged.append(current)
            current_asset = asset_id
            current = interval
    if current is not None:
        merged.append(current)
    return merged


def revenue(
    store: Store,
    buckets: Buckets,
    starts: datetime,
    ends: datetime,
    category: str | None,
    depot: str | None,
) -> None:
    """Attribute net charges to buckets, splitting shares when filtered."""
    charges = store.fetch_all(
        "SELECT id, rental_id, amount_cents, created_at FROM charges "
        "WHERE created_at >= ? AND created_at < ? ORDER BY id",
        (format_instant(starts), format_instant(ends)),
    )
    if category is None and depot is None:
        for charge in charges:
            buckets.add_revenue(
                parse_instant(str(charge["created_at"])), int(charge["amount_cents"])
            )
        return
    lines = store.fetch_all(
        "SELECT lines.reservation_id AS reservation_id, "
        "categories.code AS category_code, depots.code AS depot_code, "
        "assets.code AS asset_code FROM reservation_lines AS lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "ORDER BY depots.code, assets.code"
    )
    by_reservation: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        by_reservation.setdefault(int(line["reservation_id"]), []).append(line)
    rentals = {
        int(row["id"]): int(row["reservation_id"])
        for row in store.fetch_all("SELECT id, reservation_id FROM rentals")
    }
    for charge in charges:
        reservation_id = rentals.get(int(charge["rental_id"]))
        rental_lines = by_reservation.get(reservation_id, []) if reservation_id else []
        if not rental_lines:
            continue
        amount = int(charge["amount_cents"])
        share = abs(amount) // len(rental_lines)
        if amount < 0:
            share = -share
        remainder = amount - share * len(rental_lines)
        moment = parse_instant(str(charge["created_at"]))
        for position, line in enumerate(rental_lines):
            cents = share + (remainder if position == 0 else 0)
            if category is not None and line["category_code"] != category:
                continue
            if depot is not None and line["depot_code"] != depot:
                continue
            buckets.add_revenue(moment, cents)
