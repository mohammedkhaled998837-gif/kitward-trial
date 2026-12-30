"""Cohort loading for customer service quality.

The set-based queries behind the report: rentals returned in the
window with their money, terminal deliveries and claims, plus the
readable survey score per cohort rental. Scoring and report
assembly live in ``customer_service_quality``.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward import customer_surveys
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def cohort(store: Store, starts: datetime, ends: datetime) -> list[dict[str, Any]]:
    """Returned rentals in the window with money, deliveries, claims.

    Four set-based queries regardless of cohort size; every value
    travels as a bound parameter.
    """
    rentals = store.fetch_all(
        "SELECT rt.id AS rental_id, rt.returned_at, r.quoted_cents, "
        "c.code AS customer_code, c.name AS customer_name, "
        "c.contact AS customer_contact, c.blocked "
        "FROM rentals rt JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE rt.returned_at IS NOT NULL AND rt.returned_at >= ? "
        "AND rt.returned_at < ? ORDER BY rt.returned_at, rt.id",
        (format_instant(starts), format_instant(ends)),
    )
    if not rentals:
        return []
    ids = [int(row["rental_id"]) for row in rentals]
    encoded = json.dumps(ids)
    money = store.fetch_all(
        "SELECT rental_id, "
        "SUM(CASE WHEN kind = 'rental' THEN amount_cents ELSE 0 END) AS rental_cents, "
        "SUM(CASE WHEN kind IN ('damage', 'cleaning') THEN amount_cents ELSE 0 END) "
        "AS friction_cents, SUM(amount_cents) AS billed_cents "
        "FROM charges WHERE rental_id IN (SELECT value FROM json_each(?)) "
        "GROUP BY rental_id",
        (encoded,),
    )
    deliveries = store.fetch_all(
        "SELECT rental_id, status, scheduled_at, completed_at FROM deliveries "
        "WHERE rental_id IN (SELECT value FROM json_each(?)) "
        "AND status IN ('done', 'failed') ORDER BY id",
        (encoded,),
    )
    claims = store.fetch_all(
        "SELECT rental_id, status, claimed_cents FROM claims "
        "WHERE rental_id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (encoded,),
    )
    money_by = {int(row["rental_id"]): row for row in money}
    deliveries_by: dict[int, list[Any]] = {}
    for row in deliveries:
        deliveries_by.setdefault(int(row["rental_id"]), []).append(row)
    claims_by: dict[int, list[Any]] = {}
    for row in claims:
        claims_by.setdefault(int(row["rental_id"]), []).append(row)
    loaded: list[dict[str, Any]] = []
    for row in rentals:
        rental_id = int(row["rental_id"])
        own = money_by.get(rental_id)
        loaded.append(
            {
                "rental_id": rental_id,
                "returned_at": parse_instant(str(row["returned_at"]), field="returned_at"),
                "quoted_cents": int(row["quoted_cents"]),
                "customer_code": str(row["customer_code"]),
                "customer_name": str(row["customer_name"]),
                "customer_contact": str(row["customer_contact"] or ""),
                "blocked": bool(row["blocked"]),
                "rental_cents": int(own["rental_cents"]) if own else 0,
                "friction_cents": int(own["friction_cents"]) if own else 0,
                "billed_cents": int(own["billed_cents"]) if own else 0,
                "deliveries": deliveries_by.get(rental_id, []),
                "claims": claims_by.get(rental_id, []),
            }
        )
    return loaded


def survey_scores(store: Store, rental_ids: set[int]) -> dict[int, int]:
    """Readable survey score per cohort rental; unreadable excluded."""
    listed = customer_surveys.list_surveys(store)["surveys"]
    return {
        int(survey["rental_id"]): int(survey["score"])
        for survey in listed
        if int(survey["rental_id"]) in rental_ids
    }
