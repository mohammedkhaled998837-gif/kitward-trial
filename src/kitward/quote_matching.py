"""Quote-to-booking matching: reading the sent-quote log and deriving state.

Split from :mod:`kitward.quote_followup`, which records sent quotes and
answers follow-up questions. This module owns the derivation: parsing
sent/lost audit markers (unreadable ones counted, never guessed at),
loading every reservation ever confirmed from the audit trail, and
matching quotes to bookings greedily in sent order -- same customer,
identical window, exactly the quoted assets; one reservation converts
at most one quote, and a booking confirmed then cancelled still
counts. Status precedence lives here too so every reader judges a
quote alike: ``converted``, ``lost``, ``expired`` (earlier of the shop-entered
validity end, when one was stated, and window start reached), else
``open``. A quote recorded with no validity period reads as not set
(``valid_until`` is ``None``); no standard period is supplied.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward import markers, quotes
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

SENT_ACTION = "quote.sent"
LOST_ACTION = "quote.lost"


def quote_dict(quote_id: int, detail: dict[str, Any], *, actor: str) -> dict[str, Any]:
    sent = parse_instant(str(detail["sent_at"]), field="sent_at")
    validity_hours = quotes.checked_validity_hours(detail.get("validity_hours"))
    return {
        "id": quote_id,
        "customer_code": detail["customer_code"],
        "asset_codes": list(detail["asset_codes"]),
        "starts_at": detail["starts_at"],
        "ends_at": detail["ends_at"],
        "total_cents": detail["total_cents"],
        "sent_at": detail["sent_at"],
        "note": detail.get("note", ""),
        "sent_by": actor,
        "validity_hours": validity_hours,
        "valid_until": (
            None
            if validity_hours is None
            else format_instant(sent + timedelta(hours=validity_hours))
        ),
    }


def _readable_quote(row: dict[str, Any]) -> dict[str, Any] | None:
    """One sent-quote marker as a quote dict, or ``None`` if unreadable.

    Every guaranteed field is re-checked: a directly-written marker
    could carry anything, and an untrusted quote must not join the
    chase list or the conversion rate.
    """
    detail = markers.parse_detail(row)
    if detail is None:
        return None
    codes = detail.get("asset_codes")
    total = detail.get("total_cents")
    if (
        not isinstance(detail.get("customer_code"), str)
        or not isinstance(codes, list)
        or not codes
        or not all(isinstance(code, str) for code in codes)
        or isinstance(total, bool)
        or not isinstance(total, int)
        or total < 0
    ):
        return None
    try:
        starts = parse_instant(str(detail["starts_at"]), field="starts_at")
        ends = parse_instant(str(detail["ends_at"]), field="ends_at")
        parse_instant(str(detail["sent_at"]), field="sent_at")
        quotes.checked_validity_hours(detail.get("validity_hours"))
    except (KeyError, ValidationError):
        return None
    if ends <= starts:
        return None
    return quote_dict(int(row["id"]), detail, actor=str(row["actor"]))


def _confirmed_reservations(store: Store) -> list[dict[str, Any]]:
    """Every reservation ever confirmed, with its asset codes.

    Read from the audit trail, not current status, so a booking
    confirmed and later cancelled still counts. Two set-based queries.
    """
    rows = store.fetch_all(
        "SELECT r.id AS id, c.code AS customer_code, r.starts_at AS starts_at, "
        "r.ends_at AS ends_at, r.quoted_cents AS quoted_cents, r.status AS status, "
        "MIN(a.id) AS confirm_audit_id, MIN(a.created_at) AS confirmed_at "
        "FROM reservations AS r "
        "JOIN customers AS c ON c.id = r.customer_id "
        "JOIN audit_log AS a ON a.entity = 'reservation' AND a.entity_id = r.id "
        "AND a.action = 'reservation.confirmed' "
        "GROUP BY r.id ORDER BY confirm_audit_id"
    )
    codes_by_reservation: dict[int, list[str]] = {}
    for line in store.fetch_all(
        "SELECT rl.reservation_id AS reservation_id, a.code AS code "
        "FROM reservation_lines AS rl JOIN assets AS a ON a.id = rl.asset_id "
        "ORDER BY rl.reservation_id, a.code"
    ):
        codes_by_reservation.setdefault(int(line["reservation_id"]), []).append(str(line["code"]))
    for row in rows:
        row["asset_codes"] = codes_by_reservation.get(int(row["id"]), [])
    return rows


def load_log(store: Store, customer_code: str | None) -> tuple[list[dict[str, Any]], int]:
    """Readable sent quotes in sent order, plus the unreadable count.

    Conversion and lost state attach here so every reader judges
    status alike. Matching runs over the whole log even under a
    customer filter: conversion is a fact about the log, not the filter.
    """
    rows = store.fetch_all(
        "SELECT id, actor, detail FROM audit_log WHERE action = ? ORDER BY id",
        (SENT_ACTION,),
    )
    readable: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        quote = _readable_quote(row)
        if quote is None:
            unreadable += 1
        else:
            readable.append(quote)
    readable.sort(key=lambda quote: (quote["sent_at"], quote["id"]))

    lost: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT id, actor, detail FROM audit_log WHERE action = ? ORDER BY id",
        (LOST_ACTION,),
    ):
        detail = markers.parse_detail(row)
        quote_id = detail.get("quote_id") if detail is not None else None
        if (
            detail is None
            or isinstance(quote_id, bool)
            or not isinstance(quote_id, int)
            or not isinstance(detail.get("reason"), str)
            or not isinstance(detail.get("lost_at"), str)
        ):
            unreadable += 1
        elif quote_id not in lost:
            lost[quote_id] = {
                "lost_at": detail["lost_at"],
                "lost_reason": detail["reason"],
                "lost_by": str(row["actor"]),
            }

    reservations = _confirmed_reservations(store)
    used: set[int] = set()
    for quote in readable:
        match = None
        for reservation in reservations:
            if int(reservation["id"]) in used:
                continue
            if (
                reservation["customer_code"] == quote["customer_code"]
                and reservation["starts_at"] == quote["starts_at"]
                and reservation["ends_at"] == quote["ends_at"]
                and reservation["asset_codes"] == quote["asset_codes"]
            ):
                match = reservation
                break
        if match is not None:
            used.add(int(match["id"]))
            quote["conversion"] = {
                "reservation_id": int(match["id"]),
                "reservation_status": match["status"],
                "confirmed_at": match["confirmed_at"],
                "booked_cents": int(match["quoted_cents"]),
                "difference_cents": int(match["quoted_cents"]) - int(quote["total_cents"]),
            }
        else:
            quote["conversion"] = None
        blank = {"lost_at": None, "lost_reason": None, "lost_by": None}
        quote.update(lost.get(int(quote["id"]), blank))
    if customer_code is not None:
        readable = [q for q in readable if q["customer_code"] == customer_code]
    return readable, unreadable


def expiry(quote: dict[str, Any]) -> datetime:
    starts = parse_instant(str(quote["starts_at"]), field="starts_at")
    if quote.get("valid_until") is None:
        return starts
    return min(parse_instant(str(quote["valid_until"]), field="valid_until"), starts)


def status(quote: dict[str, Any], as_of: datetime) -> str:
    if quote["conversion"] is not None:
        return "converted"
    if quote["lost_at"] is not None:
        return "lost"
    return "expired" if as_of >= expiry(quote) else "open"
