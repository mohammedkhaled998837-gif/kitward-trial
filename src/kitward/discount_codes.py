"""Discount codes for reservation quotes, without a discount table.

The registry lives with the caller, not in the database: every call
takes a mapping of code text to definition, for example::

    {
        "SAVE10": {"percent": 10, "min_spend_cents": 5000, "max_uses": 100},
        "FLAT25": {"fixed_cents": 2500, "expires_at": "2026-12-31T00:00:00Z"},
    }

A definition carries exactly one of ``percent`` (1-90) or
``fixed_cents``, plus optional ``min_spend_cents``, a validity window
(``valid_from`` / ``expires_at``, half-open like every other window
here: the start instant counts, the expiry instant does not) and a
global ``max_uses`` cap. Code text is case-insensitive and stored
upper-case. :func:`preview_discount` prices a quote against a code and
writes nothing; :func:`apply_discount` does the same checks, enforces
the usage cap, and records the use as an audit row under
:data:`DISCOUNT_ACTION`, which is also how usage is counted and listed
(:func:`list_usage`). Percent discounts round half away from zero via
:func:`kitward.money.percent_of`; a fixed discount is capped at the
quoted total, so a total never goes below zero.

Limits of the no-table design, stated plainly:

- Definitions are whatever the caller passes on each call. Editing a
  definition changes the terms from then on; past audit rows keep the
  amounts actually given, so history stays exact. The cap counts by
  code text, so reusing the same text for a new campaign inherits the
  old campaign's uses — pick fresh text per campaign.
- Nothing links a use to a reservation. Applying records the customer
  and the quoted total; folding the discounted total into a booking is
  the caller's job, and a use is burned even if the booking never
  happens. Preview first, apply at the point of commitment.
- Usage is a marker convention over the audit log, not a proof: the
  database file is the security boundary, and direct writes to it
  could forge or erase uses. Through the API the marker cannot be
  forged, because only :func:`apply_discount` writes this action.
- The cap is global across customers and counts every recorded use,
  whenever it was evaluated. One code applies per call; stacking is a
  caller decision made by applying again to the reduced total, and
  each application burns a use of its own code.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import ledger
from kitward.discount_codes_definitions import Definition as _Definition
from kitward.discount_codes_definitions import lookup as _lookup
from kitward.discount_codes_definitions import moment as _moment
from kitward.discount_codes_definitions import validated as _validated
from kitward.discount_codes_usage import DISCOUNT_ACTION, list_usage
from kitward.discount_codes_usage import usage_count as _usage_count
from kitward.errors import ConflictError, NotFoundError, StateError
from kitward.money import format_money, percent_of, require_cents
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code

__all__ = [
    "DISCOUNT_ACTION",
    "apply_discount",
    "list_usage",
    "preview_discount",
    "validate_codes",
]


def validate_codes(codes: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Validate a caller-supplied registry and return it normalised.

    Keys are upper-case code text; each definition gains its ``kind``
    and explicit ``None`` for unset options, with validity bounds as
    canonical UTC text. Nothing is stored — the caller keeps the
    registry and passes it on every call.
    """
    return {code: definition.as_dict() for code, definition in _validated(codes).items()}


def _checked_quoted(quoted_cents: int) -> int:
    quoted = require_cents(quoted_cents, field="quoted_cents", minimum=1)
    return ledger.require_storable_cents(quoted, field="quoted_cents")


def _evaluate(definition: _Definition, quoted_cents: int, moment: datetime) -> tuple[int, int]:
    """Discount and total for a quote, or a typed refusal. Writes nothing."""
    if definition.valid_from is not None and moment < definition.valid_from:
        raise StateError(
            f"discount code {definition.code!r} is not valid until "
            f"{format_instant(definition.valid_from)}",
            code="discount_not_started",
        )
    if definition.expires_at is not None and moment >= definition.expires_at:
        raise StateError(
            f"discount code {definition.code!r} expired at {format_instant(definition.expires_at)}",
            code="discount_expired",
        )
    if quoted_cents < definition.min_spend_cents:
        raise StateError(
            f"discount code {definition.code!r} needs a quote of at least "
            f"{format_money(definition.min_spend_cents)}, got {format_money(quoted_cents)}",
            code="discount_min_spend",
        )
    if definition.percent is not None:
        discount = percent_of(quoted_cents, definition.percent)
    else:
        assert definition.fixed_cents is not None  # exactly one kind, by validation
        discount = min(definition.fixed_cents, quoted_cents)
    return discount, quoted_cents - discount


def _priced(
    definition: _Definition, quoted_cents: int, discount_cents: int, moment: datetime
) -> dict[str, Any]:
    return {
        "code": definition.code,
        "kind": definition.kind,
        "percent": definition.percent,
        "fixed_cents": definition.fixed_cents,
        "quoted_cents": quoted_cents,
        "discount_cents": discount_cents,
        "total_cents": quoted_cents - discount_cents,
        "min_spend_cents": definition.min_spend_cents,
        "valid_from": format_instant(definition.valid_from) if definition.valid_from else None,
        "expires_at": format_instant(definition.expires_at) if definition.expires_at else None,
        "evaluated_at": format_instant(moment),
    }


def preview_discount(
    codes: Mapping[str, Mapping[str, Any]],
    code: str,
    quoted_cents: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Price a quote against a code without recording a use.

    Validity window and minimum spend are checked exactly as in
    :func:`apply_discount`; the usage cap is not, because previewing
    has no store to count against. A preview therefore never promises
    that applying will succeed once the cap is reached.
    """
    definition = _lookup(_validated(codes), code)
    quoted = _checked_quoted(quoted_cents)
    moment = _moment(now)
    discount, _total = _evaluate(definition, quoted, moment)
    return _priced(definition, quoted, discount, moment)


def apply_discount(
    store: Store,
    actor: str,
    customer_code: str,
    codes: Mapping[str, Mapping[str, Any]],
    code: str,
    quoted_cents: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Apply a code to a quoted total and record the use.

    The customer must exist. Validity, minimum spend and the global
    usage cap are all enforced, and the cap count and the audit row
    share one write transaction, so concurrent applications cannot
    both slip under the cap. The returned total is exact cents for the
    caller to fold into the reservation; no booking is touched here.
    """
    actor = require_actor(actor)
    definition = _lookup(_validated(codes), code)
    quoted = _checked_quoted(quoted_cents)
    moment = _moment(now)
    discount, total = _evaluate(definition, quoted, moment)
    cleaned_customer = require_code(customer_code, field="customer_code")
    with store.transaction():
        row = store.fetch_one("SELECT id FROM customers WHERE code = ?", (cleaned_customer,))
        if row is None:
            raise NotFoundError(f"customer {cleaned_customer!r} does not exist", code="not_found")
        uses_before = _usage_count(store, definition.code)
        if definition.max_uses is not None and uses_before >= definition.max_uses:
            raise ConflictError(
                f"discount code {definition.code!r} has been used "
                f"{uses_before} of {definition.max_uses} times",
                code="discount_exhausted",
            )
        detail = (
            f"code {definition.code} customer {cleaned_customer} "
            f"quoted_cents {quoted} discount_cents {discount} total_cents {total}"
        )
        store.audit(actor, DISCOUNT_ACTION, "customer", int(row["id"]), detail)
    result = _priced(definition, quoted, discount, moment)
    result["customer_code"] = cleaned_customer
    result["uses"] = uses_before + 1
    result["max_uses"] = definition.max_uses
    result["remaining_uses"] = (
        None if definition.max_uses is None else definition.max_uses - uses_before - 1
    )
    return result
