"""Cohort loading for the revenue forecast accuracy backtest.

Reconstruction inputs judged at each origin: reservations with
their confirm/cancel/expire audit times, actual rental revenue by
start week, and quote status and conversion yield as they stood
at an origin. See :mod:`kitward.revenue_forecast_accuracy` for
the definitions.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.store import Store
from kitward.timeparse import parse_instant

WEEK = timedelta(days=7)


def stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def quote_status_at(quote: Mapping[str, Any], origin: datetime) -> str:
    """Quote status judged at ``origin``, with no later knowledge."""
    conversion = quote.get("conversion")
    if isinstance(conversion, Mapping):
        confirmed = parse_instant(str(conversion["confirmed_at"]), field="confirmed_at")
        if confirmed <= origin:
            return "converted"
    lost_at = quote.get("lost_at")
    if isinstance(lost_at, str) and parse_instant(lost_at, field="lost_at") <= origin:
        return "lost"
    expiry = parse_instant(str(quote["starts_at"]), field="starts_at")
    if quote.get("valid_until") is not None:
        expiry = min(parse_instant(str(quote["valid_until"]), field="valid_until"), expiry)
    return "expired" if origin >= expiry else "open"


def yield_at(quotes: list[dict[str, Any]], origin: datetime, history_weeks: int) -> Fraction | None:
    """Resolved-quote yield from quotes sent in the history window."""
    history_start = origin - history_weeks * WEEK
    resolved_quoted = 0
    booked = 0
    for quote in quotes:
        sent = parse_instant(str(quote["sent_at"]), field="sent_at")
        if not history_start <= sent < origin:
            continue
        status = quote_status_at(quote, origin)
        if status == "open":
            continue
        resolved_quoted += int(quote["total_cents"])
        if status == "converted":
            booked += int(quote["conversion"]["booked_cents"])
    return Fraction(booked, resolved_quoted) if resolved_quoted > 0 else None


def load(
    store: Store, range_start: datetime, range_end: datetime, as_of: datetime
) -> tuple[list[dict[str, Any]], dict[datetime, dict[str, int]]]:
    """Reservations starting in range, plus actuals by start week.

    Actuals cover one week before the first origin too, because the
    persistence baseline for the first target week needs it.
    """
    reservations = store.fetch_all(
        "SELECT id, starts_at, quoted_cents FROM reservations "
        "WHERE starts_at >= ? AND starts_at < ? ORDER BY starts_at, id",
        (stamp(range_start), stamp(range_end)),
    )
    audit: dict[int, dict[str, datetime]] = {}
    for row in store.fetch_all(
        "SELECT entity_id, action, MIN(created_at) AS first_at FROM audit_log "
        "WHERE entity = 'reservation' AND action IN "
        "('reservation.confirmed', 'reservation.cancelled', 'reservation.expired') "
        "GROUP BY entity_id, action"
    ):
        audit.setdefault(int(row["entity_id"]), {})[str(row["action"])] = parse_instant(
            str(row["first_at"]), field="created_at"
        )
    actual_by_reservation: dict[int, int] = {}
    for row in store.fetch_all(
        "SELECT r.reservation_id AS reservation_id, "
        "COALESCE(SUM(c.amount_cents), 0) AS actual_cents "
        "FROM rentals r JOIN charges c ON c.rental_id = r.id AND c.kind = 'rental' "
        "AND c.created_at <= ? GROUP BY r.reservation_id",
        (stamp(as_of),),
    ):
        actual_by_reservation[int(row["reservation_id"])] = int(row["actual_cents"])
    rental_state: dict[int, str] = {}
    for row in store.fetch_all("SELECT reservation_id, status FROM rentals"):
        rental_state[int(row["reservation_id"])] = str(row["status"])

    loaded: list[dict[str, Any]] = []
    actual_by_week: dict[datetime, dict[str, int]] = {}
    for row in reservations:
        starts = parse_instant(str(row["starts_at"]), field="starts_at")
        week = (starts - timedelta(days=starts.weekday())).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        reservation_id = int(row["id"])
        times = audit.get(reservation_id, {})
        loaded.append(
            {
                "id": reservation_id,
                "starts_at": starts,
                "week": week,
                "quoted_cents": int(row["quoted_cents"]),
                "confirmed_at": times.get("reservation.confirmed"),
                "cancelled_at": times.get("reservation.cancelled"),
                "expired_at": times.get("reservation.expired"),
            }
        )
        if reservation_id in rental_state:
            bucket = actual_by_week.setdefault(
                week, {"actual_cents": 0, "rentals": 0, "provisional": 0}
            )
            bucket["actual_cents"] += actual_by_reservation.get(reservation_id, 0)
            bucket["rentals"] += 1
            if rental_state[reservation_id] == "out":
                bucket["provisional"] += 1
    return loaded, actual_by_week
