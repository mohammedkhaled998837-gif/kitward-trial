"""Deposit custody aging: what is still held, and for how long.

Deposits are the customer's money in custody (see
:mod:`kitward.ledger`): taken at checkout, handed back only through
``refund_deposit`` or kept against the balance as an applied
payment, and never part of what the customer owes. This
report answers the custody question the settlement reports do not:
how much deposit money is still in the till, whose it is, and how
long each amount has been waiting.

Every rental that took a deposit appears in the totals. A rental's
remaining custody is its recorded deposit less its deposit refunds
(refund payments carrying the ``deposit refund`` marker, matched
case-insensitively exactly as the ledger matches them; ordinary
refunds never reduce custody) less ``applied_cents``: deposit kept
against the balance that is not already counted in the refunds.
That applied part comes from
:func:`kitward.ledger.deposit_applied_positions`, the same figure
:func:`kitward.reports.customer_balances` subtracts, so the two
reports reconcile to the cent. Deposit applied through the ledger
writes a custody row that already sits in the refunded total, so it
is not subtracted twice; deposit applied by hand (a payment with
method ``deposit`` and no custody row) stops counting as still held,
and correcting such a payment releases it back into custody.
Rentals with money still remaining are listed one by one, in two
states judged at the evaluation instant:

- ``awaiting_refund`` — the rental was returned at or before
  ``as_of`` and some deposit is still held. These are aged from the
  return instant, in whole 24-hour days, into buckets ``days_0_7``,
  ``days_8_30``, ``days_31_60``, ``days_61_90`` and ``days_over_90``.
  This is the list that needs action: the asset is back, the money
  is not.
- ``still_out`` — the asset has not come back yet at ``as_of``
  (including a return recorded after ``as_of``). Aged from checkout,
  with no bucket: holding a deposit while the asset is out is the
  normal state, however long the hire runs.

Rentals checked out after ``as_of`` held nothing at that instant and
are excluded, counted in ``not_yet_held_count``. Rentals with
nothing remaining (fully refunded or fully applied) are counted in
the totals but not listed; nothing is silently dropped.

Honest limits, stated rather than papered over. Refund payments
carry no business instant, only the time they were recorded, so the
refunded and remaining figures are the ledger's current state judged
against ``as_of`` for return/checkout timing — this report cannot
reconstruct custody as it stood on a past day. ``applied_cents`` can
be negative only when a payment correction has released deposit
that the ledger had applied with a custody row: the row stays in
the refunded total and the negative applied figure puts the money
back into remaining custody, exactly as the ledger's refundable
figure does. A refunded total above the deposit held can only arise
from direct database writes; such a rental is listed with remaining
floored at zero and the excess named in ``over_refunded_cents``
(entry and totals) and counted in ``over_refunded_count``, so the
money handed back beyond the deposit is never hidden. A returned rental with no return
instant (likewise only from direct writes) is ``awaiting_refund``
with an ``unknown`` bucket and no invented age.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.deposit_aging_support import BUCKETS as _BUCKETS
from kitward.deposit_aging_support import Instant
from kitward.deposit_aging_support import bucket as _bucket
from kitward.deposit_aging_support import customer_filter as _customer_filter
from kitward.deposit_aging_support import evaluation_instant as _evaluation_instant
from kitward.deposit_aging_support import load as _load
from kitward.errors import ValidationError
from kitward.ledger import deposit_applied_positions
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

__all__ = ["Instant", "deposit_aging", "deposit_aging_rows", "unrefunded_deposits"]


def deposit_aging(
    store: Store,
    as_of: Instant | None = None,
    *,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """Deposits still held at ``as_of``, aged by return or checkout.

    Read-only. ``as_of`` is an aware datetime or ISO-8601 text with an
    explicit offset; fractional seconds are refused (``bad_time``)
    rather than truncated across a bucket boundary. An unknown
    ``customer_code`` filter is ``customer_not_found``, not an empty
    report. See the module docstring for states, buckets and limits.
    """
    moment = _evaluation_instant(as_of)
    code = _customer_filter(store, customer_code)
    rows = _load(store, code)
    # Per rental (applied, adjustment): the adjustment is the applied
    # part not already in the refunded marker total, so subtracting
    # it (never a second copy of the rule) makes remaining custody
    # agree with the ledger and customer balances.
    positions = deposit_applied_positions(store)

    entries: list[dict[str, Any]] = []
    totals = {
        "rental_count": 0,
        "deposit_held_cents": 0,
        "refunded_cents": 0,
        "applied_cents": 0,
        "remaining_cents": 0,
        "fully_refunded_count": 0,
        "over_refunded_count": 0,
        "over_refunded_cents": 0,
        "still_out_count": 0,
        "still_out_cents": 0,
        "awaiting_refund_count": 0,
        "awaiting_refund_cents": 0,
        "not_yet_held_count": 0,
        "not_yet_held_cents": 0,
    }
    buckets = {bucket: {"count": 0, "remaining_cents": 0} for bucket in _BUCKETS}
    by_customer: dict[str, dict[str, Any]] = {}

    for row in rows:
        held = int(row["deposit_held_cents"])
        refunded = int(row["refunded_cents"])
        applied = positions.get(int(row["rental_id"]), (0, 0))[1]
        remaining = max(held - refunded - applied, 0)
        over_refunded = max(refunded + applied - held, 0)
        checked_out = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        if checked_out > moment:
            totals["not_yet_held_count"] += 1
            totals["not_yet_held_cents"] += remaining
            continue
        totals["rental_count"] += 1
        totals["deposit_held_cents"] += held
        totals["refunded_cents"] += refunded
        totals["applied_cents"] += applied
        totals["remaining_cents"] += remaining
        totals["over_refunded_cents"] += over_refunded
        if remaining == 0 and over_refunded == 0:
            totals["fully_refunded_count"] += 1
            continue
        if over_refunded:
            totals["over_refunded_count"] += 1

        returned_text = row["returned_at"]
        returned = (
            parse_instant(str(returned_text), field="returned_at")
            if returned_text is not None
            else None
        )
        if returned is not None and returned <= moment:
            state = "awaiting_refund"
            basis: datetime | None = returned
        elif returned is None and row["status"] == "returned":
            # Returned with no return instant: custody is waiting, but
            # its age is unknown and is reported as such, never guessed.
            state = "awaiting_refund"
            basis = None
        else:
            state = "still_out"
            basis = checked_out
        age_seconds = int((moment - basis).total_seconds()) if basis is not None else None
        age_days = age_seconds // 86400 if age_seconds is not None else None
        bucket = _bucket(age_days) if state == "awaiting_refund" else None

        totals[f"{state}_count"] += 1
        totals[f"{state}_cents"] += remaining
        if bucket is not None:
            buckets[bucket]["count"] += 1
            buckets[bucket]["remaining_cents"] += remaining

        entry = {
            "rental_id": int(row["rental_id"]),
            "customer_code": row["customer_code"],
            "customer_name": row["customer_name"],
            "blocked": bool(row["blocked"]),
            "state": state,
            "checked_out_at": row["checked_out_at"],
            "due_at": row["due_at"],
            "returned_at": returned_text,
            "age_basis_at": format_instant(basis) if basis is not None else None,
            "age_days": age_days,
            "age_seconds": age_seconds,
            "bucket": bucket,
            "deposit_held_cents": held,
            "refunded_cents": refunded,
            "applied_cents": applied,
            "remaining_cents": remaining,
            "over_refunded_cents": over_refunded,
            "refund_count": int(row["refund_count"]),
            "last_refund_recorded_at": row["last_refund_recorded_at"],
        }
        entries.append(entry)

        customer = by_customer.setdefault(
            str(row["customer_code"]),
            {
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "blocked": bool(row["blocked"]),
                "remaining_cents": 0,
                "over_refunded_cents": 0,
                "awaiting_refund_cents": 0,
                "awaiting_refund_count": 0,
                "still_out_cents": 0,
                "still_out_count": 0,
                "oldest_awaiting_returned_at": None,
            },
        )
        customer["remaining_cents"] += remaining
        customer["over_refunded_cents"] += over_refunded
        customer[f"{state}_cents"] += remaining
        customer[f"{state}_count"] += 1
        if state == "awaiting_refund" and returned_text is not None:
            oldest = customer["oldest_awaiting_returned_at"]
            if oldest is None or str(returned_text) < str(oldest):
                customer["oldest_awaiting_returned_at"] = returned_text

    # Action first: awaiting refunds oldest return first (unknown ages
    # last, they cannot be ranked), then still-out oldest checkout.
    def sort_key(entry: dict[str, Any]) -> tuple[int, int, str, int]:
        if entry["state"] == "awaiting_refund":
            basis = entry["age_basis_at"]
            return (0, 1 if basis is None else 0, basis or "", entry["rental_id"])
        return (1, 0, str(entry["checked_out_at"]), entry["rental_id"])

    entries.sort(key=sort_key)
    return {
        "as_of": format_instant(moment),
        "customer_code": code,
        "entries": entries,
        "entry_count": len(entries),
        "buckets": buckets,
        "by_customer": [by_customer[key] for key in sorted(by_customer)],
        "totals": totals,
    }


def unrefunded_deposits(
    store: Store,
    as_of: Instant | None = None,
    *,
    min_days: int = 0,
    customer_code: str | None = None,
) -> dict[str, Any]:
    """The exact list of returned rentals still holding deposit money.

    Only ``awaiting_refund`` entries whose whole days since return are
    at least ``min_days`` (0-36500); entries with an unknown age are
    included only at ``min_days`` 0, since no age can be proven for
    them. Oldest return first. ``total_cents`` is the sum of the
    listed remaining amounts, to the cent.
    """
    min_days = require_int(min_days, field="min_days", minimum=0, maximum=36500)
    report = deposit_aging(store, as_of, customer_code=customer_code)
    listed = [
        entry
        for entry in report["entries"]
        if entry["state"] == "awaiting_refund"
        and ((entry["age_days"] is not None and entry["age_days"] >= min_days) or min_days == 0)
    ]
    return {
        "as_of": report["as_of"],
        "customer_code": report["customer_code"],
        "min_days": min_days,
        "count": len(listed),
        "total_cents": sum(int(entry["remaining_cents"]) for entry in listed),
        "deposits": listed,
    }


def deposit_aging_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat rows for CSV/table rendering, one per listed rental."""
    entries = report.get("entries") if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, Mapping) or "rental_id" not in entry for entry in entries
    ):
        raise ValidationError("expected a deposit aging report", code="bad_report")
    return [
        {
            "rental_id": entry["rental_id"],
            "customer_code": entry["customer_code"],
            "state": entry["state"],
            "bucket": entry["bucket"],
            "checked_out_at": entry["checked_out_at"],
            "returned_at": entry["returned_at"],
            "age_days": entry["age_days"],
            "deposit_held_cents": entry["deposit_held_cents"],
            "refunded_cents": entry["refunded_cents"],
            "applied_cents": entry["applied_cents"],
            "remaining_cents": entry["remaining_cents"],
            "over_refunded_cents": entry["over_refunded_cents"],
        }
        for entry in entries
    ]
