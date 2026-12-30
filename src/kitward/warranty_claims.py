"""Warranty claims against an asset's current warranty document.

A claim is only as good as the paper behind it, so opening one
requires a *current* warranty document (see
:mod:`kitward.asset_documents`) that has not expired at the claim
instant; the document's identity is snapshotted into the claim, so a
later renewal never rewrites which warranty a claim was made under.
Claims and resolutions are audit markers on the asset (actions
:data:`OPENED_ACTION` and :data:`RESOLVED_ACTION`, JSON detail), so
there is no claims table and the history survives exactly as long as
the audit trail does. A claim's id is its opening marker's audit id.

Resolution is terminal and exact: an approved claim pays at most the
amount claimed, a rejected claim pays nothing, and neither can be
resolved twice. Amounts are recorded, not collected -- paying the
approved sum is a ledger matter for whoever receives it.

Limits: the marker convention is not proof -- the database file is
the security boundary, and a hand-written marker with unparseable
detail surfaces as an unreadable record that can never be resolved
or counted as money. A warranty document without an expiry covers
claims indefinitely, exactly as the documents register judges it.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward import asset_documents
from kitward.asset_report_support import asset_id as _asset_id
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import moment as _moment
from kitward.validation import (
    optional_text,
    require_actor,
    require_choice,
    require_code,
    require_int,
    require_text,
)
from kitward.warranty_claims_markers import (
    CLAIM_STATUSES,
    OPENED_ACTION,
    RESOLVED_ACTION,
)
from kitward.warranty_claims_markers import (
    claims as _claims,
)

__all__ = [
    "CLAIM_STATUSES",
    "OPENED_ACTION",
    "RESOLVED_ACTION",
    "_claims",
    "claim_summary",
    "list_claims",
    "open_claim",
    "resolve_claim",
]


def _checked_note(value: str) -> str:
    # optional_text alone would silently default None to ""; the note
    # has a real "" default, so a non-text note is refused typed.
    if not isinstance(value, str):
        raise ValidationError("note must be text", code="bad_text")
    return optional_text(value, field="note")


def _checked_id(claim_id: int) -> int:
    return require_int(claim_id, field="claim_id", minimum=1, maximum=2**63 - 1)


def _public(claim: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in claim.items() if key != "asset_id"}


def open_claim(
    store: Store,
    actor: str,
    asset_code: str,
    description: str,
    claimed_cents: int,
    at: datetime | str | None = None,
) -> dict[str, Any]:
    """Open a claim under the asset's current warranty document.

    Refused, writing nothing, when there is no current warranty
    document or it has expired at ``at``: a claim against lapsed
    paper is a conversation, not a claim. An identical open claim
    (same description and amount) is a duplicate, refused likewise.
    """
    actor = require_actor(actor)
    asset_code = require_code(asset_code, field="asset_code")
    description = require_text(description, field="description", max_length=500)
    claimed_cents = require_int(claimed_cents, field="claimed_cents", minimum=1)
    require_storable_cents(claimed_cents, field="claimed_cents")
    moment = utc_now() if at is None else _moment(at, field="at")
    with store.transaction():
        documents = asset_documents.list_documents(
            store, asset_code, kind="warranty", current_only=True, as_of=moment
        )
        current = documents[0] if documents else None
        if current is None or current["expired"]:
            raise StateError(
                f"asset {asset_code} has no current warranty document "
                f"covering {format_instant(moment)}",
                code="no_current_warranty",
            )
        asset_id = _asset_id(store, asset_code)
        existing, _ = _claims(store, asset_id=asset_id)
        for claim in existing:
            if (
                claim["status"] == "open"
                and claim["description"] == description
                and claim["claimed_cents"] == claimed_cents
            ):
                raise ConflictError(
                    f"asset {claim['asset_code']} already has open warranty "
                    f"claim {claim['id']} for the same description and amount",
                    code="duplicate_warranty_claim",
                )
        detail = json.dumps(
            {
                "description": description,
                "claimed_cents": claimed_cents,
                "opened_at": format_instant(moment),
                "warranty_document": {
                    "id": current["id"],
                    "title": current["title"],
                    "reference": current["reference"],
                    "expires_at": current["expires_at"],
                },
            },
            sort_keys=True,
        )
        store.audit(actor, OPENED_ACTION, "asset", asset_id, detail)
        claims, _ = _claims(store, asset_id=asset_id)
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
    if status is not None:
        # require_choice renders a refused value bounded, so a huge
        # status string is described rather than echoed whole.
        status = require_choice(status, CLAIM_STATUSES, field="status")
    asset_id = _asset_id(store, asset_code) if asset_code is not None else None
    claims, unreadable = _claims(store, asset_id=asset_id)
    if status is not None:
        claims = [claim for claim in claims if claim["status"] == status]
    return {
        "claims": [_public(claim) for claim in claims],
        "count": len(claims),
        "unreadable_records": unreadable,
    }


def resolve_claim(
    store: Store,
    actor: str,
    claim_id: int,
    approved_cents: int | None = None,
    *,
    rejected: bool = False,
    note: str = "",
    at: datetime | str | None = None,
) -> dict[str, Any]:
    """Resolve an open claim: approve an amount, or reject it.

    Exactly one outcome: ``approved_cents`` (zero to the amount
    claimed, never more) or ``rejected=True``. Resolution is
    terminal; a second resolution is refused with nothing written.
    """
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id)
    if rejected and approved_cents is not None:
        raise ValidationError("pass approved_cents or rejected=True, not both", code="bad_outcome")
    if not rejected and approved_cents is None:
        raise ValidationError("pass approved_cents or rejected=True", code="bad_outcome")
    if approved_cents is not None:
        approved_cents = require_int(approved_cents, field="approved_cents", minimum=0)
        require_storable_cents(approved_cents, field="approved_cents")
    if not isinstance(rejected, bool):
        raise ValidationError(f"rejected must be true or false, got {rejected!r}", code="bad_bool")
    note = _checked_note(note)
    moment = utc_now() if at is None else _moment(at, field="at")
    with store.transaction():
        claims, _ = _claims(store)
        claim = next((c for c in claims if c["id"] == claim_id), None)
        if claim is None:
            # A marker exists but cannot be read: refuse rather than
            # report a claim that is plainly there as missing.
            raw = store.fetch_one(
                "SELECT id FROM audit_log WHERE id = ? AND entity = 'asset' AND action = ?",
                (claim_id, OPENED_ACTION),
            )
            if raw is not None:
                raise StateError(
                    f"warranty claim {claim_id} has an unreadable record",
                    code="warranty_claim_corrupt",
                )
            raise NotFoundError(
                f"no warranty claim with id {claim_id}", code="warranty_claim_not_found"
            )
        if claim["status"] != "open":
            raise StateError(
                f"warranty claim {claim_id} is already {claim['status']}",
                code="warranty_claim_resolved",
            )
        if approved_cents is not None and approved_cents > claim["claimed_cents"]:
            raise ValidationError(
                f"approved_cents {approved_cents} exceeds claimed {claim['claimed_cents']}",
                code="approved_exceeds_claimed",
            )
        if moment < parse_instant(claim["opened_at"], field="opened_at"):
            raise ValidationError(
                "resolution instant is before the claim was opened", code="bad_time"
            )
        detail = json.dumps(
            {
                "claim_id": claim_id,
                "outcome": "rejected" if rejected else "approved",
                "approved_cents": 0 if rejected else approved_cents,
                "note": note,
                "resolved_at": format_instant(moment),
            },
            sort_keys=True,
        )
        store.audit(actor, RESOLVED_ACTION, "asset", claim["asset_id"], detail)
        claims, _ = _claims(store, asset_id=claim["asset_id"])
        resolved = next(c for c in claims if c["id"] == claim_id)
        return _public(resolved)


def claim_summary(store: Store, asset_code: str | None = None) -> dict[str, Any]:
    """Exact claim totals, for the fleet or one asset.

    Claimed money is split by outcome so open exposure never hides
    inside the grand total; approved money counts only approvals.
    """
    if asset_code is not None:
        asset_code = require_code(asset_code, field="asset_code")
    asset_id = _asset_id(store, asset_code) if asset_code is not None else None
    claims, unreadable = _claims(store, asset_id=asset_id)
    by_status: dict[str, dict[str, int]] = {}
    for status in CLAIM_STATUSES:
        subset = [claim for claim in claims if claim["status"] == status]
        by_status[status] = {
            "count": len(subset),
            "claimed_cents": sum(claim["claimed_cents"] for claim in subset),
            "approved_cents": sum(claim["approved_cents"] or 0 for claim in subset),
        }
    return {
        "asset_code": asset_code,
        "claim_count": len(claims),
        "claimed_cents": sum(claim["claimed_cents"] for claim in claims),
        "approved_cents": sum(claim["approved_cents"] or 0 for claim in claims),
        "open_claimed_cents": by_status["open"]["claimed_cents"],
        "by_status": by_status,
        "unreadable_records": unreadable,
    }
