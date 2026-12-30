"""Reading insurance claim markers back into claim records.

Split from :mod:`kitward.asset_insurance_claims` at the record seam:
this module parses filed and settled audit markers, re-validating
every figure, and counts markers it cannot read instead of guessing.
Filing and settling claims lives there.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.markers import Instant, checked_cents, parse_detail, stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import optional_text, require_int, require_text

FILED_ACTION = "insurance_claim.filed"
SETTLED_ACTION = "insurance_claim.settled"


def _moment(value: Instant | None, *, field: str) -> datetime:
    return stored_moment(value, field=field)


def _checked_id(claim_id: int) -> int:
    return require_int(claim_id, field="claim_id", minimum=1, maximum=2**63 - 1)


def _claimed_cents(value: int) -> int:
    cents = checked_cents(value, field="claimed_cents")
    if cents < 1:
        raise ValidationError("claimed_cents must be at least 1", code="bad_money")
    return cents


def _parse_policy_snapshot(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    try:
        audit_id = require_int(value["audit_id"], field="audit_id", minimum=1, maximum=2**63 - 1)
        insurer = require_text(value["insurer"], field="insurer", max_length=200)
        policy_number = require_text(value["policy_number"], field="policy_number", max_length=100)
        premium = checked_cents(value["premium_cents"], field="premium_cents")
        excess = checked_cents(value["excess_cents"], field="excess_cents")
        starts = _moment(value["starts_at"], field="starts_at")
        ends = _moment(value["ends_at"], field="ends_at")
        require_window(starts, ends, field="policy window")
    except (KeyError, ValidationError):
        return None
    return {
        "audit_id": audit_id,
        "insurer": insurer,
        "policy_number": policy_number,
        "premium_cents": premium,
        "excess_cents": excess,
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "_starts": starts,
        "_ends": ends,
    }


def _parse_filed(row: dict[str, Any]) -> dict[str, Any] | None:
    detail = parse_detail(row)
    if detail is None:
        return None
    try:
        description = require_text(detail["description"], field="description", max_length=500)
        claimed = _claimed_cents(detail["claimed_cents"])
        incident = _moment(detail["incident_at"], field="incident_at")
        filed = _moment(detail["filed_at"], field="filed_at")
        reference = optional_text(detail["reference"], field="reference", max_length=100)
    except (KeyError, ValidationError):
        return None
    policy = _parse_policy_snapshot(detail.get("policy"))
    if policy is None or filed < incident:
        return None
    if not policy["_starts"] <= incident < policy["_ends"]:
        return None
    return {
        "description": description,
        "claimed_cents": claimed,
        "incident_at": format_instant(incident),
        "filed_at": format_instant(filed),
        "reference": reference,
        "policy": {key: val for key, val in policy.items() if not key.startswith("_")},
    }


def _parse_settled(row: dict[str, Any]) -> dict[str, Any] | None:
    detail = parse_detail(row)
    if detail is None:
        return None
    try:
        claim_id = _checked_id(detail["claim_id"])
        outcome = detail["outcome"]
        approved = checked_cents(detail["approved_cents"], field="approved_cents")
        payout = checked_cents(detail["payout_cents"], field="payout_cents")
        note = optional_text(detail["note"], field="note")
        settled = _moment(detail["settled_at"], field="settled_at")
    except (KeyError, ValidationError):
        return None
    if outcome not in ("settled", "rejected"):
        return None
    if outcome == "rejected" and (approved != 0 or payout != 0):
        return None
    if payout > approved:
        return None
    return {
        "claim_id": claim_id,
        "outcome": outcome,
        "approved_cents": approved,
        "payout_cents": payout,
        "note": note,
        "settled_at": format_instant(settled),
    }


def _claims(
    store: Store, *, asset_id: int | None = None
) -> tuple[list[dict[str, Any]], int, dict[int, int]]:
    """Every readable claim oldest first, plus unreadable markers.

    One set-based query over both marker actions. The third result
    counts unreadable markers per asset id, so a write against an
    asset with a corrupt claim record can refuse rather than risk a
    duplicate filing or a second settlement.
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
        (FILED_ACTION, SETTLED_ACTION, asset_id, asset_id),
    )
    claims: dict[int, dict[str, Any]] = {}
    unreadable = 0
    unreadable_by_asset: dict[int, int] = {}

    def mark_unreadable(row: dict[str, Any]) -> None:
        nonlocal unreadable
        unreadable += 1
        owner = int(row["asset_id"])
        unreadable_by_asset[owner] = unreadable_by_asset.get(owner, 0) + 1

    for row in rows:
        if row["action"] == FILED_ACTION:
            parsed = _parse_filed(row)
            if parsed is None:
                mark_unreadable(row)
                continue
            claims[int(row["id"])] = {
                "id": int(row["id"]),
                "asset_id": int(row["asset_id"]),
                "asset_code": row["asset_code"],
                "asset_name": row["asset_name"],
                "asset_status": row["asset_status"],
                "category_code": row["category_code"],
                "depot_code": row["depot_code"],
                "description": parsed["description"],
                "claimed_cents": parsed["claimed_cents"],
                "incident_at": parsed["incident_at"],
                "filed_at": parsed["filed_at"],
                "reference": parsed["reference"],
                "policy": parsed["policy"],
                "status": "open",
                "filed_by": row["actor"],
                "approved_cents": None,
                "excess_applied_cents": None,
                "payout_cents": None,
                "unrecovered_cents": None,
                "settlement_note": None,
                "settled_by": None,
                "settled_at": None,
            }
            continue
        settlement = _parse_settled(row)
        if settlement is None:
            mark_unreadable(row)
            continue
        claim = claims.get(settlement["claim_id"])
        if claim is None or claim["asset_id"] != int(row["asset_id"]):
            mark_unreadable(row)
            continue
        # A settlement that contradicts the claim it names -- more
        # approved than claimed, a payout the excess does not leave,
        # or an instant before filing -- is not a settlement.
        excess = int(claim["policy"]["excess_cents"])
        expected_payout = max(settlement["approved_cents"] - excess, 0)
        if (
            claim["status"] != "open"
            or settlement["approved_cents"] > claim["claimed_cents"]
            or settlement["payout_cents"] != expected_payout
            or settlement["settled_at"] < claim["filed_at"]
        ):
            mark_unreadable(row)
            continue
        claim["status"] = settlement["outcome"]
        claim["approved_cents"] = settlement["approved_cents"]
        claim["excess_applied_cents"] = settlement["approved_cents"] - settlement["payout_cents"]
        claim["payout_cents"] = settlement["payout_cents"]
        claim["unrecovered_cents"] = claim["claimed_cents"] - settlement["payout_cents"]
        claim["settlement_note"] = settlement["note"]
        claim["settled_by"] = row["actor"]
        claim["settled_at"] = settlement["settled_at"]
    return list(claims.values()), unreadable, unreadable_by_asset


def _public(claim: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in claim.items() if key != "asset_id"}
