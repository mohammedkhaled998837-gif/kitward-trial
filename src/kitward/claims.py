"""Damage claims against rented assets, settled through the ledger.

A claim records damage to one asset on one rental and follows it through
assessment to an insurer settlement::

    open -> assessed -> approved -> settled
      \\        \\
       +--------+-> rejected

The customer-facing side of damage is a ``damage`` charge on the rental
(added at return or by hand); a claim is the recovery side. When a claim
settles, the assessed amount is posted back to the rental as a negative
``damage`` adjustment charge, because the insurer, not the customer,
covers that part. Settlement is the only transition that touches money,
and it can run at most once: ``settled`` and ``rejected`` are terminal.

Only one claim per rental and asset may be in flight (``open`` or
``assessed``) at a time; a second one for the same damage is a duplicate,
not a second recovery. Once a claim is approved, settled or rejected, a
fresh claim for newly found damage may be opened.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from kitward.claims_queries import claim_summary, get_claim, list_claims
from kitward.claims_support import ACTIVE_STATUSES as _ACTIVE_STATUSES
from kitward.claims_support import CLAIM_STATUSES
from kitward.claims_support import checked_cents as _checked_cents
from kitward.claims_support import checked_id as _checked_id
from kitward.claims_support import claim_row as _claim_row
from kitward.claims_support import transition as _transition
from kitward.errors import ConflictError, ValidationError
from kitward.ledger import insert_charge, rental_row
from kitward.money import format_money
from kitward.store import Store, coded_id, refuse_future_money_event, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_code

__all__ = [
    "CLAIM_STATUSES",
    "approve_claim",
    "assess_claim",
    "claim_summary",
    "get_claim",
    "list_claims",
    "open_claim",
    "reject_claim",
    "settle_claim",
]


def open_claim(
    store: Store,
    actor: str,
    rental_id: int,
    asset_code: str,
    claimed_cents: int,
    insurer: str = "",
    policy_ref: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Open a damage claim for one asset on a rental.

    The asset must be one of the rental's reservation lines: damage to
    equipment the customer never took out is not this rental's claim.
    ``claimed_cents`` is what is asked of the insurer and must be
    positive; what is actually recovered is set later by assessment.
    """
    actor = require_actor(actor)
    rental_id = _checked_id(rental_id, field="rental_id")
    asset_code = require_code(asset_code, field="asset_code")
    claimed_cents = _checked_cents(claimed_cents, field="claimed_cents", minimum=1)
    insurer = optional_text(insurer, field="insurer", max_length=120)
    policy_ref = optional_text(policy_ref, field="policy_ref", max_length=120)
    note = optional_text(note, field="note")
    with store.transaction():
        rental = rental_row(store, rental_id)
        asset_id = coded_id(store, "assets", asset_code, exists_message=True)
        line = store.fetch_one(
            "SELECT asset_id FROM reservation_lines WHERE reservation_id = ? AND asset_id = ?",
            (rental["reservation_id"], asset_id),
        )
        if line is None:
            raise ConflictError(
                f"asset {asset_code!r} is not on rental {rental_id}; "
                "a claim covers only equipment that went out on the rental",
                code="asset_not_on_rental",
            )
        duplicate = store.fetch_one(
            "SELECT id, status FROM claims WHERE rental_id = ? AND asset_id = ? "
            "AND status IN ('open', 'assessed') ORDER BY id LIMIT 1",
            (rental_id, asset_id),
        )
        if duplicate is not None:
            raise ConflictError(
                f"rental {rental_id} already has an active claim for "
                f"{asset_code!r} (claim {duplicate['id']}, {duplicate['status']}); "
                "finish it before opening another",
                code="duplicate_claim",
            )
        cursor = store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "assessed_cents, insurer, policy_ref, note, created_at, settled_at) "
            "VALUES (?, ?, 'open', ?, NULL, ?, ?, ?, ?, NULL)",
            (
                rental_id,
                asset_id,
                claimed_cents,
                insurer,
                policy_ref,
                note,
                format_instant(utc_now()),
            ),
        )
        claim_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "claim.open",
            "claim",
            claim_id,
            f"rental {rental_id} asset {asset_code} claimed {claimed_cents}"
            + (f" insurer {insurer}" if insurer else "")
            + (f" policy {policy_ref}" if policy_ref else ""),
        )
        return _claim_row(store, claim_id)


def _run_transition(
    store: Store,
    actor: str,
    claim_id: int,
    *,
    allowed: tuple[str, ...],
    verb: str,
    update: Callable[[dict[str, Any]], tuple[str, tuple[Any, ...]]],
    action: str,
    detail: Callable[[dict[str, Any]], str],
) -> dict[str, Any]:
    """One claim transition: guard, update, audit, fresh row, atomically."""
    with store.transaction():
        claim = _transition(store, claim_id, allowed=allowed, verb=verb)
        sql, params = update(claim)
        store.connection.execute(sql, params)
        store.audit(actor, action, "claim", claim_id, detail(claim))
        return _claim_row(store, claim_id)


def assess_claim(store: Store, actor: str, claim_id: int, assessed_cents: int) -> dict[str, Any]:
    """Record the assessed recovery: ``open`` to ``assessed``.

    The assessed amount may be below, equal to or above the claimed
    amount -- assessment is the insurer's figure, not a cap -- and may
    be zero, which settles later without touching the ledger.
    """
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id, field="claim_id")
    assessed_cents = _checked_cents(assessed_cents, field="assessed_cents", minimum=0)
    return _run_transition(
        store,
        actor,
        claim_id,
        allowed=("open",),
        verb="assessed",
        update=lambda claim: (
            "UPDATE claims SET status = 'assessed', assessed_cents = ? WHERE id = ?",
            (assessed_cents, claim_id),
        ),
        action="claim.assess",
        detail=lambda claim: (
            f"rental {claim['rental_id']} asset {claim['asset_code']} "
            f"claimed {claim['claimed_cents']} assessed {assessed_cents}"
        ),
    )


def approve_claim(store: Store, actor: str, claim_id: int) -> dict[str, Any]:
    """Approve an assessed claim for settlement."""
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id, field="claim_id")
    return _run_transition(
        store,
        actor,
        claim_id,
        allowed=("assessed",),
        verb="approved",
        update=lambda claim: ("UPDATE claims SET status = 'approved' WHERE id = ?", (claim_id,)),
        action="claim.approve",
        detail=lambda claim: (
            f"rental {claim['rental_id']} asset {claim['asset_code']} "
            f"assessed {claim['assessed_cents']}"
        ),
    )


def reject_claim(store: Store, actor: str, claim_id: int, reason: str = "") -> dict[str, Any]:
    """Reject an open or assessed claim; nothing reaches the ledger.

    The reason, when given, is appended to the claim note so the record
    keeps both what was claimed and why it was turned down.
    """
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id, field="claim_id")
    reason = optional_text(reason, field="reason")

    def update(claim: dict[str, Any]) -> tuple[str, tuple[Any, ...]]:
        note = str(claim["note"])
        if reason:
            note = f"{note} (rejected: {reason})" if note else f"rejected: {reason}"
        return "UPDATE claims SET status = 'rejected', note = ? WHERE id = ?", (note, claim_id)

    return _run_transition(
        store,
        actor,
        claim_id,
        allowed=_ACTIVE_STATUSES,
        verb="rejected",
        update=update,
        action="claim.reject",
        detail=lambda claim: (
            f"rental {claim['rental_id']} asset {claim['asset_code']} "
            f"claimed {claim['claimed_cents']}" + (f" reason {reason}" if reason else "")
        ),
    )


def _refuse_tax_mismatch(store: Store, rental_id: int, assessed_cents: int, taxable: bool) -> None:
    """The settlement answer must mirror the damage it offsets.

    Damage nets per tax type (legacy NULL reads taxed, as everywhere):
    one type standing, the opposite answer is refused; both standing,
    a claim larger than its own type is refused -- one claim per type
    is the way through. No damage standing, nothing to mirror.
    """
    if assessed_cents <= 0:
        return
    nets = {True: 0, False: 0}
    for row in store.fetch_all(
        "SELECT amount_cents, taxable FROM charges WHERE rental_id = ? AND kind = 'damage'",
        (rental_id,),
    ):
        nets[row["taxable"] is None or int(row["taxable"]) == 1] += int(row["amount_cents"])
    standing = [kind for kind, net in nets.items() if net > 0]
    if not standing:
        return
    if len(standing) == 1:
        if taxable is not standing[0]:
            kind = standing[0]
            raise ConflictError(
                f"damage on rental {rental_id} is {'taxed' if kind else 'untaxed'} "
                f"({format_money(nets[kind])} standing); settle with "
                f"--taxed {'yes' if kind else 'no'}, not --taxed "
                f"{'yes' if taxable else 'no'}",
                code="claim_tax_mismatch",
            )
        return
    if assessed_cents > nets[taxable]:
        raise ConflictError(
            f"damage on rental {rental_id} is mixed: {format_money(nets[True])} taxed "
            f"and {format_money(nets[False])} untaxed; one claim of "
            f"{format_money(assessed_cents)} settled --taxed "
            f"{'yes' if taxable else 'no'} would credit the wrong tax base; "
            "open one claim per type",
            code="claim_tax_mismatch",
        )


def settle_claim(
    store: Store,
    actor: str,
    claim_id: int,
    settled_at: datetime | None = None,
    taxable: bool | None = None,
) -> dict[str, Any]:
    """Settle an approved claim, crediting the rental with the recovery.

    A positive assessed amount is posted as a negative ``damage``
    adjustment charge on the rental, so the customer's balance drops by
    exactly what the insurer covers. A zero assessment settles the claim
    with no ledger entry. The returned row carries the charge under
    ``settlement_charge`` (``None`` when nothing was posted).
    ``settled_at`` defaults to now; pass it when recording a settlement
    after the fact.

    ``taxable`` is mandatory and explicit: whether the settlement
    credit carries tax, mirroring the tax treatment of the damage
    charge it offsets. It is never assumed from the kind -- a credit
    against untaxed damage compensation settled as taxable would
    shrink the tax base below the rent. Anything but ``True`` or
    ``False`` (including leaving it out) is refused ``bad_taxable``
    before anything is written, zero assessment included, and the
    answer is recorded in the audit detail. The answer is also
    checked against the damage standing on the rental: the opposite
    of a single-type damage, or one claim spanning mixed taxed and
    untaxed damage, is refused ``claim_tax_mismatch`` with nothing
    written.
    """
    actor = require_actor(actor)
    claim_id = _checked_id(claim_id, field="claim_id")
    if settled_at is not None and (
        not isinstance(settled_at, datetime) or settled_at.tzinfo is None
    ):
        raise ValidationError(
            "settled_at must be an aware datetime with an explicit offset", code="bad_time"
        )
    if settled_at is not None and settled_at.microsecond:
        # Stored instants have second precision; truncating would move
        # the settlement silently, so fractional seconds are refused.
        raise ValidationError("settled_at must not carry fractional seconds", code="bad_time")
    if not isinstance(taxable, bool):
        raise ValidationError(
            "taxable must be stated as yes or no: whether the settlement "
            "credit carries tax, mirroring the damage charge it offsets",
            code="bad_taxable",
        )
    settled = settled_at if settled_at is not None else utc_now()
    refuse_future_money_event(store, settled, event="settlement")
    with store.transaction():
        claim = _transition(store, claim_id, allowed=("approved",), verb="settled")
        assessed_cents = int(claim["assessed_cents"] or 0)
        _refuse_tax_mismatch(store, int(claim["rental_id"]), assessed_cents, taxable)
        charge = None
        if assessed_cents > 0:
            charge = insert_charge(
                store,
                int(claim["rental_id"]),
                "damage",
                -assessed_cents,
                f"claim {claim_id} insurer settlement",
                event_at=settled,
                taxable=taxable,
            )
        store.connection.execute(
            "UPDATE claims SET status = 'settled', settled_at = ? WHERE id = ?",
            (format_instant(settled), claim_id),
        )
        store.audit(
            actor,
            "claim.settle",
            "claim",
            claim_id,
            f"rental {claim['rental_id']} asset {claim['asset_code']} "
            f"assessed {assessed_cents} settled {format_instant(settled)} "
            f"taxed {'yes' if taxable else 'no'}",
        )
        result = _claim_row(store, claim_id)
        result["settlement_charge"] = charge
        return result
