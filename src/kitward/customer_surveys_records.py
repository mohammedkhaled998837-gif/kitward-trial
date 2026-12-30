"""Survey marker records: constants and set-based loading."""

from __future__ import annotations

import json
from typing import Any

from kitward import markers
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

RECORDED_ACTION = "customer_survey.recorded"

MIN_SCORE = 1
MAX_SCORE = 5
# Scores at or below this count as low in summaries and, by default,
# on the follow-up work list.
LOW_SCORE = 2


def parse_recorded(row: dict[str, Any]) -> dict[str, Any] | None:
    detail = markers.parse_detail(row)
    if detail is None:
        return None
    score = detail.get("score")
    comment = detail.get("comment")
    recorded_at = detail.get("recorded_at")
    if isinstance(score, bool) or not isinstance(score, int):
        return None
    if not MIN_SCORE <= score <= MAX_SCORE:
        return None
    if not isinstance(comment, str):
        return None
    if not isinstance(recorded_at, str):
        return None
    try:
        recorded_at = format_instant(parse_instant(recorded_at, field="recorded_at"))
    except ValidationError:
        return None
    return {"score": score, "comment": comment, "recorded_at": recorded_at}


def surveys(store: Store) -> tuple[list[dict[str, Any]], int]:
    """Every readable survey oldest first, plus the unreadable count.

    Two set-based queries: the markers joined to their rental and
    customer, then the reservation lines of every surveyed rental,
    so depot/category attribution never degrades into a query per
    survey. A marker whose rental is gone is unreadable, not
    silently dropped.
    """
    rows = store.fetch_all(
        "SELECT al.id, al.actor, al.detail, al.entity_id AS rental_id, "
        "r.status AS rental_status, r.returned_at, "
        "cu.code AS customer_code, cu.name AS customer_name, "
        "cu.contact AS customer_contact "
        "FROM audit_log al "
        "LEFT JOIN rentals r ON r.id = al.entity_id "
        "LEFT JOIN reservations res ON res.id = r.reservation_id "
        "LEFT JOIN customers cu ON cu.id = res.customer_id "
        "WHERE al.entity = 'rental' AND al.action = ? ORDER BY al.id",
        (RECORDED_ACTION,),
    )
    found: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        parsed = parse_recorded(row)
        if parsed is None or row["customer_code"] is None:
            unreadable += 1
            continue
        found.append(
            {
                "id": int(row["id"]),
                "rental_id": int(row["rental_id"]),
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "customer_contact": row["customer_contact"],
                "score": parsed["score"],
                "comment": parsed["comment"],
                "recorded_at": parsed["recorded_at"],
                "recorded_by": row["actor"],
                "rental_status": row["rental_status"],
                "returned_at": row["returned_at"],
                "asset_codes": [],
                "depot_codes": [],
                "category_codes": [],
            }
        )
    if found:
        rental_ids = sorted({survey["rental_id"] for survey in found})
        lines = store.fetch_all(
            "SELECT r.id AS rental_id, a.code AS asset_code, "
            "d.code AS depot_code, c.code AS category_code "
            "FROM rentals r "
            "JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id "
            "JOIN assets a ON a.id = rl.asset_id "
            "JOIN depots d ON d.id = a.depot_id "
            "JOIN categories c ON c.id = a.category_id "
            "WHERE r.id IN (SELECT value FROM json_each(?)) ORDER BY a.code",
            (json.dumps(rental_ids),),
        )
        by_rental: dict[int, dict[str, set[str]]] = {}
        for line in lines:
            groups = by_rental.setdefault(
                int(line["rental_id"]),
                {"asset_codes": set(), "depot_codes": set(), "category_codes": set()},
            )
            groups["asset_codes"].add(str(line["asset_code"]))
            groups["depot_codes"].add(str(line["depot_code"]))
            groups["category_codes"].add(str(line["category_code"]))
        for survey in found:
            attribution = by_rental.get(survey["rental_id"])
            if attribution is None:
                continue
            survey["asset_codes"] = sorted(attribution["asset_codes"])
            survey["depot_codes"] = sorted(attribution["depot_codes"])
            survey["category_codes"] = sorted(attribution["category_codes"])
    return found, unreadable
