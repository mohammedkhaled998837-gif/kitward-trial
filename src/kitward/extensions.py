"""Extending a rental that is already out.

An extension moves the due instant of an ``out`` rental later and charges
for the extra billable days at the daily rates snapshotted on the
reservation lines, so a price change after booking never rewrites what
the customer already agreed to. The reservation's ``ends_at`` moves with
the due instant: confirmation, availability and calendar checks all read
the reservation window, so leaving it behind would let a later booking
confirm over equipment this rental still holds.

Extra days are cumulative, not per extension: they are the billable days
of the whole window from the reservation start to the new due instant,
minus the billable days to the current due instant, under the standard
two-hour grace. Extending a whole-day booking by up to the grace is
therefore free, one second past it bills a day, and chaining small free
extensions cannot re-spend the grace -- the day count only ever moves
forward. A booking that already used its grace (a 26-hour hire billed
as one day) bills a further day as soon as it is extended past due,
because the grace was spent on the original quote.

Lines already brought back by a partial return are neither priced nor
conflict-checked: the customer no longer holds them, so an extension
charges only the lines still out and a new booking of a returned line
never blocks it.

The extension window ``[due_at, new_due_at)`` must be free for every
asset still out on the rental, half-open like every other window: no overlapping
confirmed or fulfilled reservation (the rental's own reservation
excluded), no scheduled or in-progress maintenance, no planned or
in-transit transfer, and the asset must not have gone into maintenance,
retirement or loss since checkout. :func:`quote_extension` reports those
clashes without writing anything; :func:`extend_rental` refuses with a
conflict and leaves due date, charges and audit untouched.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward import damage_waiver
from kitward.errors import ConflictError, EnvironmentError_, StateError, ValidationError
from kitward.extensions_conflicts import conflicts as _conflicts
from kitward.ledger import insert_charge, rental_row, require_storable_cents, reservation_lines
from kitward.money import format_money
from kitward.partial_returns import returned_asset_ids
from kitward.pricing import GRACE, PricingRule, priced_segment_cents
from kitward.store import Store
from kitward.timeparse import billable_days, format_instant, parse_instant
from kitward.validation import require_actor, require_int

# SQLite integers are signed 64-bit; anything larger cannot be bound as
# a query parameter, so refuse it typed instead of crashing.
_MAX_STORED_INT = 2**63 - 1


def _checked_id(rental_id: int) -> int:
    return require_int(rental_id, field="rental_id", minimum=1, maximum=_MAX_STORED_INT)


def _checked_new_due(new_due_at: datetime) -> datetime:
    """Validate the requested due instant and canonicalise it.

    Stored instants have second precision, so the request is truncated
    to whole seconds in UTC before anything is priced or compared;
    pricing an untruncated instant would bill for time that is never
    stored.
    """
    if not isinstance(new_due_at, datetime) or new_due_at.tzinfo is None:
        raise ValidationError(
            "new_due_at must be an aware datetime with an explicit offset", code="bad_time"
        )
    return parse_instant(format_instant(new_due_at), field="new_due_at")


def _extension_context(
    store: Store, rental_id: int, new_due_at: datetime
) -> tuple[dict[str, Any], datetime, list[dict[str, Any]]]:
    """The rental, its current due instant and its lines, if extendable.

    Raises the same typed errors for a missing rental, a rental that is
    not out, and a new due instant that does not move the rental
    forward, so quoting and extending can never disagree about what is
    a valid request.
    """
    rental = rental_row(store, rental_id)
    if rental["status"] != "out":
        raise StateError(
            f"rental {rental_id} is {rental['status']}, not out; it cannot be extended",
            code="not_out",
        )
    due_at = parse_instant(str(rental["due_at"]), field="due_at")
    if new_due_at <= due_at:
        raise ValidationError(
            f"new_due_at {format_instant(new_due_at)} must be after the current "
            f"due instant {rental['due_at']}",
            code="bad_window",
        )
    returned = returned_asset_ids(store, int(rental["id"]))
    lines = [
        line
        for line in reservation_lines(store, int(rental["reservation_id"]))
        if int(line["asset_id"]) not in returned
    ]
    if not lines:
        raise StateError(
            f"rental {rental_id} has no lines still out; it cannot be extended",
            code="not_out",
        )
    return rental, due_at, lines


def _priced(
    store: Store, rental: dict[str, Any], lines: list[dict[str, Any]], new_due_at: datetime
) -> dict[str, Any]:
    """Extra days and exact cents for moving the due instant.

    Cumulative billable days from the reservation start, as the module
    docstring describes. The extra segment is priced under the pricing
    rule stored on the reservation (migration 22), so a customer
    discount or weekend uplift agreed at booking applies to extension
    days exactly as to the original days. A reservation priced before
    the rule was stored keeps the plain daily total, and the quote
    says the discount was not recorded rather than inventing one.
    """
    reservation = store.fetch_one(
        "SELECT starts_at, ends_at, quoted_cents, pricing_weekend_uplift_percent, "
        "pricing_long_threshold_days, pricing_long_discount_percent, "
        "pricing_customer_discount_percent, pricing_weekend_days, "
        "pricing_weekend_timezone, damage_waiver_percent, damage_waiver_cents, "
        "damage_waiver_cap_cents FROM reservations WHERE id = ?",
        (rental["reservation_id"],),
    )
    if reservation is None:
        raise EnvironmentError_(
            f"reservation {rental['reservation_id']} could not be read; nothing was extended",
            code="extension_read_failed",
        )
    starts_at = parse_instant(str(reservation["starts_at"]), field="starts_at")
    due_at = parse_instant(str(rental["due_at"]), field="due_at")
    old_days = billable_days(starts_at, due_at, grace=GRACE)
    extra_days = billable_days(starts_at, new_due_at, grace=GRACE) - old_days
    daily_total = sum(int(line["daily_rate_cents"]) for line in lines)
    try:
        rule = PricingRule(
            weekend_uplift_percent=int(reservation["pricing_weekend_uplift_percent"]),
            long_rental_threshold_days=reservation["pricing_long_threshold_days"],
            long_rental_discount_percent=int(reservation["pricing_long_discount_percent"]),
            customer_discount_percent=int(reservation["pricing_customer_discount_percent"]),
            weekend_days=tuple(
                int(day) for day in str(reservation["pricing_weekend_days"]).split(",")
            )
            if reservation["pricing_weekend_days"]
            else None,
            weekend_timezone=reservation["pricing_weekend_timezone"],
        )
        quoted = int(reservation["quoted_cents"])
    except (TypeError, ValueError) as exc:
        raise EnvironmentError_(
            "the stored pricing rule could not be read; nothing was extended",
            code="extension_read_failed",
        ) from exc
    rule_stored = bool(
        rule.weekend_uplift_percent
        or rule.long_rental_discount_percent
        or rule.customer_discount_percent
        or rule.long_rental_threshold_days is not None
        or rule.weekend_days is not None
    )
    original_days = billable_days(
        starts_at,
        parse_instant(str(reservation["ends_at"]), field="ends_at"),
        grace=GRACE,
    )
    long_earned = (
        rule.long_rental_threshold_days is not None
        and original_days >= rule.long_rental_threshold_days
    )
    segment_start = starts_at + timedelta(days=old_days)
    priced_lines = []
    for line in lines:
        rate = int(line["daily_rate_cents"])
        charge = (
            priced_segment_cents(
                segment_start, extra_days, rate, rule, long_discount_earned=long_earned
            )
            if rule_stored
            else extra_days * rate
        )
        priced_lines.append(
            {
                "asset_code": line["asset_code"],
                "daily_rate_cents": rate,
                "extra_days": extra_days,
                "charge_cents": charge,
            }
        )
    charge_cents = require_storable_cents(
        sum(line["charge_cents"] for line in priced_lines), field="extension_cents"
    )
    plain_cents = extra_days * daily_total
    pricing_note = ""
    if not rule_stored and quoted != original_days * sum(
        int(line["daily_rate_cents"])
        for line in reservation_lines(store, int(rental["reservation_id"]))
    ):
        pricing_note = (
            "this booking was priced before its pricing rule was recorded, "
            "so any discount on it is not recorded and extension days are "
            "charged at the plain daily rate"
        )
    waiver = damage_waiver.stored_waiver(reservation)
    waiver_note = ""
    if waiver["percent"]:
        waiver_note = (
            "damage waiver: no further waiver fee is charged for extension "
            f"days, and the same single cap of {format_money(waiver['cap_cents'])} "
            "still applies at return, so extension days are covered at no "
            "extra fee"
        )
    return {
        "extra_days": extra_days,
        "daily_rate_cents": daily_total,
        "plain_cents": plain_cents,
        "discount_cents": plain_cents - charge_cents,
        "customer_discount_percent": rule.customer_discount_percent if rule_stored else 0,
        "charge_cents": charge_cents,
        "pricing_note": pricing_note,
        "waiver_note": waiver_note,
        "lines": priced_lines,
    }


def quote_extension(store: Store, rental_id: int, new_due_at: datetime) -> dict[str, Any]:
    """Price extending an out rental, writing nothing.

    Returns the exact extra days and cents the extension would charge,
    per asset line, plus ``available`` and every ``conflicts`` entry
    holding an asset during the extension window. An unavailable quote
    is still priced, so the caller can see what the extension would
    cost once the clash is resolved. A rental that is not out, or a
    new due instant that does not move it forward, is refused with the
    same typed errors :func:`extend_rental` raises.
    """
    checked_id = _checked_id(rental_id)
    checked_due = _checked_new_due(new_due_at)
    rental, due_at, lines = _extension_context(store, checked_id, checked_due)
    priced = _priced(store, rental, lines, checked_due)
    conflicts = _conflicts(
        store, rental, lines, format_instant(due_at), format_instant(checked_due)
    )
    return {
        "rental_id": checked_id,
        "customer_code": rental["customer_code"],
        "status": rental["status"],
        "current_due_at": rental["due_at"],
        "new_due_at": format_instant(checked_due),
        "extra_days": priced["extra_days"],
        "daily_rate_cents": priced["daily_rate_cents"],
        "plain_cents": priced["plain_cents"],
        "discount_cents": priced["discount_cents"],
        "customer_discount_percent": priced["customer_discount_percent"],
        "charge_cents": priced["charge_cents"],
        "pricing_note": priced["pricing_note"],
        "waiver_note": priced["waiver_note"],
        "lines": priced["lines"],
        "available": not conflicts,
        "conflicts": conflicts,
    }


def extend_rental(store: Store, actor: str, rental_id: int, new_due_at: datetime) -> dict[str, Any]:
    """Extend an out rental to a later due instant, charging extra days.

    The whole move is one transaction: conflicts are re-checked under
    the write lock, the extra-days charge is inserted as a ``rental``
    charge (no charge row when the extension stays within the grace),
    the rental's ``due_at`` and its reservation's ``ends_at`` move
    together, and the extension is audited. A clash raises
    ``booking_conflict`` naming the asset and leaves due date, charges
    and audit exactly as they were.

    Returns the rental row plus an ``extension`` summary: previous and
    new due instants, extra days, the summed daily rate, the exact
    charge in cents and the charge row itself (``None`` when free).
    """
    checked_actor = require_actor(actor)
    checked_id = _checked_id(rental_id)
    checked_due = _checked_new_due(new_due_at)
    with store.transaction():
        rental, due_at, lines = _extension_context(store, checked_id, checked_due)
        due_text = format_instant(due_at)
        new_due_text = format_instant(checked_due)
        conflicts = _conflicts(store, rental, lines, due_text, new_due_text)
        if conflicts:
            raise ConflictError(
                f"rental {checked_id} cannot be extended to {new_due_text}: "
                f"{conflicts[0]['reason']}",
                code="booking_conflict",
            )
        priced = _priced(store, rental, lines, checked_due)
        charge = None
        if priced["charge_cents"] > 0:
            charge = insert_charge(
                store,
                checked_id,
                "rental",
                priced["charge_cents"],
                f"extension {priced['extra_days']} day(s) to {new_due_text} at "
                f"{format_money(priced['daily_rate_cents'])} per day",
            )
        store.connection.execute(
            "UPDATE rentals SET due_at = ? WHERE id = ?", (new_due_text, checked_id)
        )
        store.connection.execute(
            "UPDATE reservations SET ends_at = ? WHERE id = ?",
            (new_due_text, rental["reservation_id"]),
        )
        store.audit(
            checked_actor,
            "rental.extend",
            "rental",
            checked_id,
            f"due {due_text} to {new_due_text}, {priced['extra_days']} extra "
            f"day(s), {priced['charge_cents']} cents",
        )
        result = rental_row(store, checked_id)
        result["extension"] = {
            "previous_due_at": due_text,
            "new_due_at": new_due_text,
            "extra_days": priced["extra_days"],
            "daily_rate_cents": priced["daily_rate_cents"],
            "plain_cents": priced["plain_cents"],
            "discount_cents": priced["discount_cents"],
            "customer_discount_percent": priced["customer_discount_percent"],
            "charge_cents": priced["charge_cents"],
            "pricing_note": priced["pricing_note"],
            "waiver_note": priced["waiver_note"],
            "charge": charge,
        }
        return result
