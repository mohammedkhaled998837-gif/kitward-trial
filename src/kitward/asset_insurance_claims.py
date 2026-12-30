"""Insurance claims against the policy covering an asset at an incident.

Filing a claim asks the insurance register (see
:mod:`kitward.insurance`) which policy covered the asset at the
*incident* instant, not at the filing instant: a loss in the last
week of a policy is still that policy's loss when it is reported
after renewal. The covering policy -- insurer, number, premium,
excess and window -- is snapshotted into the claim marker, so a
later renewal or correction never rewrites which policy a claim was
made under. An incident no recorded policy covers is refused; there
is nothing to claim against.

Claims and settlements are audit markers on the asset (actions
:data:`FILED_ACTION` and :data:`SETTLED_ACTION`, JSON detail), so
there is no claims table. A claim's id is its filing marker's audit
id. Settlement is terminal and exact: the insurer approves at most
the amount claimed, the snapshotted excess is deducted from the
approved amount, and the payout is what remains (never below zero).
A rejected claim approves and pays nothing. Amounts are recorded,
not collected -- banking the payout is a ledger matter.

Limits: the marker convention is not proof -- the database file is
the security boundary, and a hand-written marker with unparseable
detail surfaces as an unreadable record that is never listed,
counted as money, or settled. Cover is whatever the register says
at the incident instant; whether the loss is actually covered by
the policy wording is the insurer's judgement, recorded here as
the settlement outcome.
"""

from __future__ import annotations

from typing import Any

from kitward import insurance
from kitward.asset_report_support import asset_id as _asset_id
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.insurance_claim_records import (
    FILED_ACTION,
    SETTLED_ACTION,
    _checked_id,
    _claimed_cents,
    _claims,
    _moment,
    _public,
)
from kitward.markers import Instant, checked_cents, write_marker
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_code, require_text

CLAIM_STATUSES = ("open", "settled", "rejected")


def _refuse_unreadable(asset_code: str, unreadable_by_asset: dict[int, int], asset_id: int) -> None:
    if unreadable_by_asset.get(asset_id):
        raise StateError(
            f"asset {asset_code!r} has an unreadable insurance claim record; "
            "refusing to guess its claims",
            code="insurance_claim_corrupt",
        )


def file_claim(
    store: Store,
    actor: str,
    asset_code: str,
    description: str,
    claimed_cents: int,
    incident_at: Instant,
    *,
    filed_at: Instant | None = None,
    reference: str = "",
) -> dict[str, Any]:
    """File a claim under the policy covering the incident instant.

    Refused, writing nothing, when no recorded policy covers the
    incident, when the filing predates the incident, or when an
    identical claim (same description, amount and incident) is
    already open. The covering policy is snapshotted into the claim.
    """
    actor = require_actor(actor)
    asset_code = require_code(asset_code, field="asset_code")
    description = require_text(description, field="description", max_length=500)
    claimed = _claimed_cents(claimed_cents)
    incident = _moment(incident_at, field="incident_at")
    filed = _moment(filed_at, field="filed_at")
    if filed < incident:
        raise ValidationError("filed_at is before the incident", code="bad_time")
    reference = optional_text(reference, field="reference", max_length=100)
    with store.transaction():
        asset_id = _asset_id(store, asset_code)
        cover = insurance.coverage_check(store, asset_code, at=incident)
        policy = cover["policy"]
        if not cover["covered"] or policy is None:
            raise StateError(
                f"asset {asset_code!r} had no insurance cover at {format_instant(incident)}",
                code="no_covering_policy",
            )
        existing, _, unreadable_by_asset = _claims(store, asset_id=asset_id)
        _refuse_unreadable(asset_code, unreadable_by_asset, asset_id)
        for claim in existing:
            if (
                claim["status"] == "open"
                and claim["description"] == description
                and claim["claimed_cents"] == claimed
                and claim["incident_at"] == format_instant(incident)
            ):
                raise ConflictError(
                    f"asset {asset_code!r} already has open insurance "
                    f"claim {claim['id']} for the same incident and amount",
                    code="duplicate_insurance_claim",
                )
        detail = {
            "description": description,
            "claimed_cents": claimed,
            "incident_at": format_instant(incident),
            "filed_at": format_instant(filed),
            "reference": reference,
            "policy": {
                "audit_id": policy["audit_id"],
                "insurer": policy["insurer"],
                "policy_number": policy["policy_number"],
                "premium_cents": policy["premium_cents"],
                "excess_cents": policy["excess_cents"],
                "starts_at": policy["starts_at"],
                "ends_at": policy["ends_at"],
            },
        }
        write_marker(store, actor, FILED_ACTION, "asset", asset_id, detail)
        claims, _, _ = _claims(store, asset_id=asset_id)
        return _public(claims[-1])


def list_claims(
    store: Store,
    asset_code: str | None = None,
    *,
    status: str | None = None,
) -> dict[str, Any]:
    """Claims oldest first, optionally for one asset or status.

    An unknown asset is an error, not an empty list. Unreadable
    markers are counted, never listed as claims.
    """
    if status is not None and status not in CLAIM_STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(CLAIM_STATUSES)}, got {status!r}",
            code="bad_choice",
        )
    asset_id = _asset_id(store, asset_code) if asset_code is not None else None
    claims, unreadable, _ = _claims(store, asset_id=asset_id)
    if status is not None:
        claims = [claim for claim in claims if claim["status"] == status]
    return {
        "claims": [_public(claim) for claim in claims],
        "count": len(claims),
        "unreadable_records": unreadable,
    }


def settle_claim(
    store: Store,
    actor: str,
    claim_id: int,
    approved_cents: int | None = None,
    *,
    rejected: bool = False,
    note: str = "",
    at: Instant | None = None,
) -> dict[str, Any]:
    """Settle an open claim: approve an amount, or reject it.

    Exactly one outcome: ``approved_cents`` (zero to the amount
    claimed, never more) or ``rejected=True``. The snapshotted
    excess is deducted from the approved amount; the payout is the
    remainder, floored at zero. Settlement is terminal; a second
    settlement is refused with nothing written.
    """
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id)
    if not isinstance(rejected, bool):
        raise ValidationError(f"rejected must be true or false, got {rejected!r}", code="bad_bool")
    if rejected and approved_cents is not None:
        raise ValidationError("pass approved_cents or rejected=True, not both", code="bad_outcome")
    if not rejected and approved_cents is None:
        raise ValidationError("pass approved_cents or rejected=True", code="bad_outcome")
    approved = (
        checked_cents(approved_cents, field="approved_cents") if approved_cents is not None else 0
    )
    note = optional_text(note, field="note")
    moment = _moment(at, field="at")
    with store.transaction():
        claims, _, unreadable_by_asset = _claims(store)
        claim = next((c for c in claims if c["id"] == claim_id), None)
        if claim is None:
            # A marker exists but cannot be read: refuse rather than
            # report a claim that is plainly there as missing.
            raw = store.fetch_one(
                "SELECT id FROM audit_log WHERE id = ? AND entity = 'asset' AND action = ?",
                (claim_id, FILED_ACTION),
            )
            if raw is not None:
                raise StateError(
                    f"insurance claim {claim_id} has an unreadable record",
                    code="insurance_claim_corrupt",
                )
            raise NotFoundError(
                f"no insurance claim with id {claim_id}", code="insurance_claim_not_found"
            )
        _refuse_unreadable(claim["asset_code"], unreadable_by_asset, claim["asset_id"])
        if claim["status"] != "open":
            raise StateError(
                f"insurance claim {claim_id} is already {claim['status']}",
                code="insurance_claim_settled",
            )
        if approved > claim["claimed_cents"]:
            raise ValidationError(
                f"approved_cents {approved} exceeds claimed {claim['claimed_cents']}",
                code="approved_exceeds_claimed",
            )
        if format_instant(moment) < claim["filed_at"]:
            raise ValidationError(
                "settlement instant is before the claim was filed", code="bad_time"
            )
        payout = max(approved - int(claim["policy"]["excess_cents"]), 0)
        detail = {
            "claim_id": claim_id,
            "outcome": "rejected" if rejected else "settled",
            "approved_cents": approved,
            "payout_cents": payout,
            "note": note,
            "settled_at": format_instant(moment),
        }
        write_marker(store, actor, SETTLED_ACTION, "asset", claim["asset_id"], detail)
        claims, _, _ = _claims(store, asset_id=claim["asset_id"])
        settled = next(c for c in claims if c["id"] == claim_id)
        return _public(settled)


def claim_summary(store: Store, asset_code: str | None = None) -> dict[str, Any]:
    """Exact claim totals, for the fleet or one asset.

    Claimed money is split by outcome so open exposure never hides
    inside the grand total. ``by_policy`` rolls the same figures up
    per snapshotted policy, so what each policy has cost and paid
    reconciles cent-for-cent with the headline totals.
    """
    if asset_code is not None:
        asset_code = require_code(asset_code, field="asset_code")
    asset_id = _asset_id(store, asset_code) if asset_code is not None else None
    claims, unreadable, _ = _claims(store, asset_id=asset_id)
    by_status: dict[str, dict[str, int]] = {}
    for status in CLAIM_STATUSES:
        subset = [claim for claim in claims if claim["status"] == status]
        by_status[status] = {
            "count": len(subset),
            "claimed_cents": sum(claim["claimed_cents"] for claim in subset),
            "approved_cents": sum(claim["approved_cents"] or 0 for claim in subset),
            "payout_cents": sum(claim["payout_cents"] or 0 for claim in subset),
        }
    policies: dict[tuple[str, str], dict[str, Any]] = {}
    for claim in claims:
        key = (claim["policy"]["insurer"], claim["policy"]["policy_number"])
        row = policies.setdefault(
            key,
            {
                "insurer": key[0],
                "policy_number": key[1],
                "claim_count": 0,
                "open_count": 0,
                "claimed_cents": 0,
                "approved_cents": 0,
                "payout_cents": 0,
                "open_claimed_cents": 0,
            },
        )
        row["claim_count"] += 1
        row["claimed_cents"] += claim["claimed_cents"]
        row["approved_cents"] += claim["approved_cents"] or 0
        row["payout_cents"] += claim["payout_cents"] or 0
        if claim["status"] == "open":
            row["open_count"] += 1
            row["open_claimed_cents"] += claim["claimed_cents"]
    return {
        "asset_code": asset_code,
        "claim_count": len(claims),
        "claimed_cents": sum(claim["claimed_cents"] for claim in claims),
        "approved_cents": sum(claim["approved_cents"] or 0 for claim in claims),
        "excess_applied_cents": sum(claim["excess_applied_cents"] or 0 for claim in claims),
        "payout_cents": sum(claim["payout_cents"] or 0 for claim in claims),
        "unrecovered_cents": sum(claim["unrecovered_cents"] or 0 for claim in claims),
        "open_claimed_cents": by_status["open"]["claimed_cents"],
        "by_status": by_status,
        "by_policy": [policies[key] for key in sorted(policies)],
        "unreadable_records": unreadable,
    }
