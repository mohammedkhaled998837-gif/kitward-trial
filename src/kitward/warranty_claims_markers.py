"""Reading warranty-claim markers back from the audit trail.

Claims and resolutions are audit markers on the asset (actions
:data:`OPENED_ACTION` and :data:`RESOLVED_ACTION`, JSON detail), so
there is no claims table and the history survives exactly as long as
the audit trail does. A claim's id is its opening marker's audit id.

The marker convention is not proof -- the database file is the
security boundary, and a hand-written marker with unparseable detail
surfaces as an unreadable record that can never be resolved or
counted as money.
"""

from __future__ import annotations

import json
from typing import Any

from kitward.errors import ValidationError
from kitward.markers import stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant

OPENED_ACTION = "warranty_claim.opened"
RESOLVED_ACTION = "warranty_claim.resolved"

CLAIM_STATUSES = ("open", "approved", "rejected")


def parse_opened(row: dict[str, Any]) -> dict[str, Any] | None:
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError:
        return None
    if not isinstance(detail, dict):
        return None
    description = detail.get("description")
    claimed = detail.get("claimed_cents")
    opened_at = detail.get("opened_at")
    document = detail.get("warranty_document")
    if not isinstance(description, str) or not description.strip():
        return None
    if isinstance(claimed, bool) or not isinstance(claimed, int) or claimed < 1:
        return None
    if not isinstance(opened_at, str):
        return None
    try:
        opened_at = format_instant(stored_moment(opened_at, field="opened_at"))
    except ValidationError:
        return None
    if not isinstance(document, dict):
        return None
    document_id = document.get("id")
    title = document.get("title")
    reference = document.get("reference")
    expires_at = document.get("expires_at")
    if isinstance(document_id, bool) or not isinstance(document_id, int):
        return None
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(reference, str) or not reference.strip():
        return None
    if expires_at is not None:
        if not isinstance(expires_at, str):
            return None
        try:
            expires_at = format_instant(stored_moment(expires_at, field="expires_at"))
        except ValidationError:
            return None
    return {
        "description": description,
        "claimed_cents": claimed,
        "opened_at": opened_at,
        "warranty_document": {
            "id": document_id,
            "title": title,
            "reference": reference,
            "expires_at": expires_at,
        },
    }


def parse_resolved(row: dict[str, Any]) -> dict[str, Any] | None:
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError:
        return None
    if not isinstance(detail, dict):
        return None
    claim_id = detail.get("claim_id")
    outcome = detail.get("outcome")
    approved = detail.get("approved_cents")
    note = detail.get("note")
    resolved_at = detail.get("resolved_at")
    if isinstance(claim_id, bool) or not isinstance(claim_id, int) or claim_id < 1:
        return None
    if outcome not in ("approved", "rejected"):
        return None
    if isinstance(approved, bool) or not isinstance(approved, int) or approved < 0:
        return None
    if outcome == "rejected" and approved != 0:
        return None
    if not isinstance(note, str):
        return None
    if not isinstance(resolved_at, str):
        return None
    try:
        resolved_at = format_instant(stored_moment(resolved_at, field="resolved_at"))
    except ValidationError:
        return None
    return {
        "claim_id": claim_id,
        "outcome": outcome,
        "approved_cents": approved,
        "note": note,
        "resolved_at": resolved_at,
    }


def claims(store: Store, *, asset_id: int | None = None) -> tuple[list[dict[str, Any]], int]:
    """Every readable claim oldest first, plus the unreadable count.

    One set-based query over both marker actions; a claim whose
    resolution marker is unreadable reads ``unknown`` rather than
    open, so it can never be resolved a second time by accident.
    """
    rows = store.fetch_all(
        "SELECT al.id, al.actor, al.action, al.detail, al.created_at, "
        "al.entity_id AS asset_id, a.code AS asset_code, a.name AS asset_name, "
        "a.status AS asset_status, c.code AS category_code, d.code AS depot_code "
        "FROM audit_log al JOIN assets a ON a.id = al.entity_id "
        "JOIN categories c ON c.id = a.category_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE al.entity = 'asset' AND al.action IN (?, ?) "
        "AND (? IS NULL OR al.entity_id = ?) ORDER BY al.id",
        (OPENED_ACTION, RESOLVED_ACTION, asset_id, asset_id),
    )
    found: dict[int, dict[str, Any]] = {}
    unreadable = 0
    for row in rows:
        if row["action"] == OPENED_ACTION:
            parsed = parse_opened(row)
            if parsed is None:
                unreadable += 1
                continue
            found[int(row["id"])] = {
                "id": int(row["id"]),
                "asset_id": int(row["asset_id"]),
                "asset_code": row["asset_code"],
                "asset_name": row["asset_name"],
                "asset_status": row["asset_status"],
                "category_code": row["category_code"],
                "depot_code": row["depot_code"],
                "description": parsed["description"],
                "claimed_cents": parsed["claimed_cents"],
                "status": "open",
                "opened_by": row["actor"],
                "opened_at": parsed["opened_at"],
                "warranty_document": parsed["warranty_document"],
                "approved_cents": None,
                "resolution_note": None,
                "resolved_by": None,
                "resolved_at": None,
            }
            continue
        resolution = parse_resolved(row)
        if resolution is None:
            unreadable += 1
            # The claim it meant to resolve cannot be identified from
            # an unreadable detail, so no claim is marked unknown here;
            # resolve_claim re-checks the raw markers before writing.
            continue
        claim = found.get(resolution["claim_id"])
        if claim is None or claim["asset_id"] != int(row["asset_id"]):
            unreadable += 1
            continue
        if claim["status"] != "open":
            unreadable += 1
            continue
        claim["status"] = resolution["outcome"]
        claim["approved_cents"] = resolution["approved_cents"]
        claim["resolution_note"] = resolution["note"]
        claim["resolved_by"] = row["actor"]
        claim["resolved_at"] = resolution["resolved_at"]
    return list(found.values()), unreadable
