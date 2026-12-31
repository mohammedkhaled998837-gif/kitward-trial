"""Window measurement for rate-change impact analysis.

Split from kitward.price_elasticity at the measurement seam: exact
presentation, the evaluation instant, booked-window and revenue
loading, one measured window side, and the per-change entry with
its elasticity classification.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import window_fields
from kitward.store import Store
from kitward.timeparse import Instant as Instant
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import MAX_LIMIT as MAX_LIMIT
from kitward.trend_support import as_of_moment as evaluation
from kitward.trend_support import rounded as rounded

__all__ = [
    "MAX_LIMIT",
    "MAX_WINDOW_DAYS",
    "Event",
    "Instant",
    "Row",
    "Span",
    "booked",
    "classify",
    "entry",
    "evaluation",
    "percent",
    "revenue_events",
    "rounded",
    "share",
    "side",
]

Row = dict[str, Any]
Span = tuple[datetime, datetime]
Event = tuple[datetime, str, int]
MAX_WINDOW_DAYS = 3650


def percent(part: Fraction, whole: Fraction) -> float | None:
    """``part`` as a percentage of ``whole``; ``None`` over zero."""
    return None if whole == 0 else rounded(part * 100 / whole)


def booked(
    store: Store, asset_ids: list[int], start: datetime, end: datetime
) -> tuple[dict[int, list[Span]], dict[int, list[datetime]]]:
    """Merged confirmed/fulfilled line windows per asset, plus starts.

    One set-based query over the span any window touches; merging
    keeps overlapping lines from double-counting booked seconds,
    while unmerged starts still count every booking that began.
    """
    merged: dict[int, list[Span]] = {i: [] for i in asset_ids}
    starts: dict[int, list[datetime]] = {i: [] for i in asset_ids}
    if not asset_ids or end <= start:
        return merged, starts
    placeholders = ", ".join("?" for _ in asset_ids)
    rows = store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at FROM reservation_lines rl "  # noqa: S608
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND r.starts_at < ? AND r.ends_at > ? "
        f"AND rl.asset_id IN ({placeholders}) "
        "ORDER BY rl.asset_id, r.starts_at, r.ends_at",
        (format_instant(end), format_instant(start), *asset_ids),
    )
    raw: dict[int, list[Span]] = {i: [] for i in asset_ids}
    for row in rows:
        span_start = parse_instant(str(row["starts_at"]), field="starts_at")
        raw[int(row["asset_id"])].append(
            (span_start, parse_instant(str(row["ends_at"]), field="ends_at"))
        )
        starts[int(row["asset_id"])].append(span_start)
    for asset_id, spans in raw.items():
        for span_start, span_end in sorted(spans):
            if span_end <= span_start:
                continue
            if merged[asset_id] and span_start <= merged[asset_id][-1][1]:
                last_start, last_end = merged[asset_id][-1]
                merged[asset_id][-1] = (last_start, max(last_end, span_end))
            else:
                merged[asset_id].append((span_start, span_end))
    return merged, starts


def revenue_events(
    store: Store, asset_ids: list[int], start: datetime, end: datetime
) -> dict[int, list[Event]]:
    """Charges attributed per asset: (created, kind, cents) events.

    The split mirrors :func:`kitward.reports.revenue`, including
    SQLite's truncating integer division, so negative charges
    split exactly as the revenue report splits them.
    """
    events: dict[int, list[Event]] = {i: [] for i in asset_ids}
    if not asset_ids or end <= start:
        return events
    placeholders = ", ".join("?" for _ in asset_ids)
    charges = store.fetch_all(
        "SELECT c.kind, c.amount_cents, c.created_at, rt.reservation_id "  # noqa: S608
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? "
        "AND EXISTS (SELECT 1 FROM reservation_lines rl "
        "WHERE rl.reservation_id = rt.reservation_id "
        f"AND rl.asset_id IN ({placeholders})) ORDER BY c.id",
        (format_instant(start), format_instant(end), *asset_ids),
    )
    if not charges:
        return events
    reservation_ids = sorted({int(c["reservation_id"]) for c in charges})
    line_placeholders = ", ".join("?" for _ in reservation_ids)
    lines = store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id FROM reservation_lines rl "  # noqa: S608
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        f"WHERE rl.reservation_id IN ({line_placeholders}) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        tuple(reservation_ids),
    )
    lines_by_reservation: dict[int, list[int]] = {}
    for line in lines:
        lines_by_reservation.setdefault(int(line["reservation_id"]), []).append(
            int(line["asset_id"])
        )
    wanted = set(asset_ids)
    for charge in charges:
        line_assets = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not line_assets:
            continue
        amount, count = int(charge["amount_cents"]), len(line_assets)
        share = abs(amount) // count
        if amount < 0:
            share = -share
        remainder = amount - share * count
        created = parse_instant(str(charge["created_at"]), field="created_at")
        for position, line_asset in enumerate(line_assets):
            if line_asset in wanted:
                cents = share + (remainder if position == 0 else 0)
                events[line_asset].append((created, str(charge["kind"]), cents))
    return events


def side(
    start: datetime,
    end: datetime,
    intervals: list[Span],
    starts: list[datetime],
    events: list[Event],
    *,
    complete: bool,
) -> Row:
    """One measured window: utilisation, bookings and revenue."""
    window_seconds = max(int((end - start).total_seconds()), 0)
    booked_seconds = sum(
        int((min(span_end, end) - max(span_start, start)).total_seconds())
        for span_start, span_end in intervals
        if min(span_end, end) > max(span_start, start)
    )
    revenue = sum(c for created, _k, c in events if start <= created < end)
    rental_revenue = sum(
        c for created, kind, c in events if kind == "rental" and start <= created < end
    )
    return {
        **window_fields(format_instant(start), format_instant(end), window_seconds),
        "complete": complete,
        "booked_seconds": booked_seconds,
        "utilization_percent": percent(Fraction(booked_seconds), Fraction(window_seconds)),
        "bookings_started": sum(1 for moment in starts if start <= moment < end),
        "revenue_cents": revenue,
        "rental_revenue_cents": rental_revenue,
        "revenue_per_booked_day_cents": (
            rounded(Fraction(revenue * 86400, booked_seconds)) if booked_seconds else None
        ),
    }


def classify(elasticity: Fraction | None) -> str:
    if elasticity is None or elasticity == -1:
        return "insufficient_data" if elasticity is None else "unit_elastic"
    if elasticity > 0:
        return "perverse"
    return "elastic" if elasticity < -1 else "inelastic"


def share(side_row: Row) -> Fraction | None:
    seconds = side_row["window_seconds"]
    return Fraction(side_row["booked_seconds"], seconds) if seconds else None


def entry(asset: Row, change: Row, before: Row, after: Row) -> Row:
    """One change with its before/after measurement and elasticity."""
    old_rate, new_rate = int(change["old_daily_rate_cents"]), int(change["new_daily_rate_cents"])
    price_change = Fraction(new_rate - old_rate, old_rate) if old_rate else None
    before_share, after_share = share(before), share(after)
    reasons = [
        name
        for name, failed in (
            ("before_window_empty", not before["window_seconds"]),
            ("after_window_empty", not after["window_seconds"]),
            ("zero_old_rate", old_rate == 0),
            ("zero_before_utilization", before_share == 0),
        )
        if failed
    ]
    elasticity = (
        ((after_share - before_share) / before_share) / price_change
        if price_change not in (None, 0) and before_share and after_share is not None
        else None
    )
    revenue_before, revenue_after = int(before["revenue_cents"]), int(after["revenue_cents"])
    return {
        "change_id": int(change["id"]),
        "asset_code": asset["code"],
        "depot_code": asset["depot_code"],
        "category_code": asset["category_code"],
        "changed_at": change["changed_at"],
        "recorded_at": change["recorded_at"],
        "actor": change["actor"],
        "reason": change["reason"],
        "old_daily_rate_cents": old_rate,
        "new_daily_rate_cents": new_rate,
        "delta_cents": new_rate - old_rate,
        "direction": "increase" if new_rate > old_rate else "decrease",
        "price_change_percent": rounded(price_change * 100) if price_change is not None else None,
        "before": before,
        "after": after,
        "utilization_change_percentage_points": (
            rounded((after_share - before_share) * 100)
            if before_share is not None and after_share is not None
            else None
        ),
        "utilization_change_percent": (
            percent(after_share - before_share, before_share)
            if before_share and after_share is not None
            else None
        ),
        "revenue_change_cents": revenue_after - revenue_before,
        "revenue_change_percent": (
            percent(Fraction(revenue_after - revenue_before), Fraction(revenue_before))
            if revenue_before > 0
            else None
        ),
        "elasticity": rounded(elasticity) if elasticity is not None else None,
        "classification": classify(elasticity),
        "insufficient_reasons": reasons,
        "_elasticity_exact": elasticity,
    }
