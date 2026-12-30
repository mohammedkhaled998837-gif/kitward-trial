"""Payment behaviour data loading: customers and classified events.

Events keep the ledger's distinctions: ``payment`` is money in, an
ordinary ``refund`` is money back out, a ``writeoff`` settles debt
without cash, and ``deposit`` rows plus deposit refunds (the
``deposit refund`` note marker, case-insensitive) are custody
movements beside settlement money. :mod:`kitward.payment_behaviour`
owns the report rollups; this module owns loading the customers and
their window events, classified and grouped by customer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def _classify(event: dict[str, Any]) -> str:
    kind = str(event["kind"])
    if kind == "refund" and str(event["note"]).lower().startswith("deposit refund"):
        return "deposit_refund"
    if kind == "deposit":
        return "deposit_received"
    return kind  # payment, refund or writeoff, as stored


def _load(
    store: Store, start: datetime, end: datetime
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    customers = store.fetch_all(
        "SELECT id, code, name, contact, blocked FROM customers ORDER BY code"
    )
    events = store.fetch_all(
        "SELECT p.customer_id, p.rental_id, p.kind, p.amount_cents, p.method, "
        "p.note, p.created_at, rt.returned_at FROM payments p "
        "LEFT JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.created_at >= ? AND p.created_at < ? "
        "ORDER BY p.customer_id, p.created_at, p.id",
        (format_instant(start), format_instant(end)),
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for event in events:
        event["class"] = _classify(event)
        event["instant"] = parse_instant(str(event["created_at"]))
        grouped.setdefault(int(event["customer_id"]), []).append(event)
    return customers, grouped
