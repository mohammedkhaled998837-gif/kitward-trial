"""Demand pattern cohort loading: filter checks and scoped reservations."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def cohort(store: Store, starts: datetime, ends: datetime) -> list[dict[str, Any]]:
    """Reservations starting in the window, with every line attached.

    One set-based query; lines arrive ordered by depot then asset code
    so the quoted remainder lands on the same first line the revenue
    breakdown would give it to. Reservations with no lines cannot be
    created through the booking path, but a directly-written row would
    still count as a start with no assets demanded.
    """
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, "
        "reservations.customer_id AS customer_id, "
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at, "
        "reservations.quoted_cents AS quoted_cents, "
        "assets.id AS asset_id, assets.code AS asset_code, "
        "categories.code AS category_code, depots.code AS depot_code "
        "FROM reservations "
        "LEFT JOIN reservation_lines AS lines ON lines.reservation_id = reservations.id "
        "LEFT JOIN assets ON assets.id = lines.asset_id "
        "LEFT JOIN categories ON categories.id = assets.category_id "
        "LEFT JOIN depots ON depots.id = assets.depot_id "
        "WHERE reservations.status IN ('confirmed', 'fulfilled') "
        "AND reservations.starts_at >= ? AND reservations.starts_at < ? "
        "ORDER BY reservations.starts_at, reservations.id, depots.code, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    cohort: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for row in rows:
        if current is None or current["id"] != int(row["reservation_id"]):
            start = parse_instant(str(row["starts_at"]))
            finish = parse_instant(str(row["ends_at"]))
            current = {
                "id": int(row["reservation_id"]),
                "customer_id": int(row["customer_id"]),
                "starts_at": start,
                "duration_seconds": int((finish - start).total_seconds()),
                "quoted_cents": int(row["quoted_cents"]),
                "lines": [],
            }
            cohort.append(current)
        if row["asset_id"] is not None:
            current["lines"].append(
                {
                    "asset_id": int(row["asset_id"]),
                    "asset_code": str(row["asset_code"]),
                    "category_code": str(row["category_code"]),
                    "depot_code": str(row["depot_code"]),
                }
            )
    return cohort


def scoped(
    cohort: list[dict[str, Any]], category: str | None, depot: str | None
) -> list[dict[str, Any]]:
    """Apply the filter, keeping quoted shares of matching lines only.

    The quoted split is computed across all lines first, then matching
    shares are kept, so a filtered total is exactly the matching part
    of the unfiltered one. A reservation with no matching line drops
    out entirely.
    """
    scoped: list[dict[str, Any]] = []
    for reservation in cohort:
        lines = reservation["lines"]
        quoted = int(reservation["quoted_cents"])
        if lines:
            share = quoted // len(lines)
            remainder = quoted - share * len(lines)
        else:
            share, remainder = 0, 0
        matching = []
        for position, line in enumerate(lines):
            cents = share + (remainder if position == 0 else 0)
            if category is not None and line["category_code"] != category:
                continue
            if depot is not None and line["depot_code"] != depot:
                continue
            matching.append({**line, "quoted_cents": cents})
        if (category is not None or depot is not None) and not matching:
            continue
        scoped.append({**reservation, "lines": matching})
    return scoped
