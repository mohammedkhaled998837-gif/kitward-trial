"""Reservations: quoting, confirmation conflicts, expiry and availability.

A reservation starts life as a draft: it snapshots each asset's daily rate
and deposit onto its lines and quotes the window, but it blocks nothing.
Confirmation is the moment the booking becomes a promise, so every clash
is re-checked inside the write transaction at confirm time: another
confirmed or fulfilled reservation for the same asset, a scheduled or
in-progress maintenance order, a planned or in-transit transfer, or an
asset that has since gone into maintenance, retirement or loss.

All windows are half-open, ``[starts_at, ends_at)``: an asset returned at
09:00 can go out again at 09:00, and back-to-back bookings that only
touch never conflict.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from kitward import damage_waiver, pricing, selection
from kitward.booking_checks import MAX_SELECTION as _MAX_SELECTION
from kitward.booking_checks import MAX_STORED_INT as _MAX_STORED_INT
from kitward.booking_checks import RESERVATION_STATUSES as RESERVATION_STATUSES
from kitward.booking_checks import checked_codes as _checked_codes
from kitward.booking_checks import checked_reservation_id as _checked_reservation_id
from kitward.booking_checks import checked_window as _checked_window
from kitward.booking_checks import reservation_dict as _reservation_dict
from kitward.booking_conflicts import _conflict as _conflict
from kitward.booking_lifecycle import cancel_reservation as cancel_reservation
from kitward.booking_lifecycle import confirm_reservation as confirm_reservation
from kitward.booking_lifecycle import expire_reservations as expire_reservations
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import optional_text, require_actor, require_code

__all__ = [
    "RESERVATION_STATUSES",
    "cancel_reservation",
    "confirm_reservation",
    "create_reservation",
    "expire_reservations",
    "find_available_assets",
    "get_reservation",
    "list_reservations",
    "move_reservation",
]


def create_reservation(
    store: Store,
    actor: str,
    customer_code: str,
    starts_at: datetime,
    ends_at: datetime,
    asset_codes: Sequence[str] | None = None,
    kit_codes: Sequence[str] | None = None,
    note: str = "",
    pricing_rule: pricing.PricingRule | None = None,
    quoted_days: int | None = None,
    damage_waiver_percent: int | None = None,
) -> dict[str, Any]:
    """Draft a reservation for named assets and/or whole kits.

    Kits expand to their member assets. Naming the same asset twice, once
    directly and once through a kit or through two kits, is refused: the
    customer would be quoted twice for one physical item. Rates and
    deposits are snapshotted onto the lines, so later price changes never
    rewrite a quote that has already been given. Retired and lost assets
    cannot even be drafted; an asset in maintenance may be drafted but
    will block confirmation until it is back in service.

    An optional ``pricing_rule`` adjusts this reservation's quote only:
    weekend uplift and discounts fold into ``quoted_cents``, while the
    lines still snapshot the plain daily rates and deposits, and the
    deposit is unchanged. The returned reservation then also carries
    the quote breakdown (``days``, ``base_cents``,
    ``weekend_uplift_cents``, ``discount_cents`` and ``rental_cents``,
    the last equal to ``quoted_cents``). The breakdown is reported at
    creation and recorded in the audit detail; ``quoted_cents`` is the
    stored, authoritative total that confirmation and checkout use, so
    later reads of the reservation do not repeat the breakdown.

    ``quoted_days`` names the hire length directly for date-only
    bookings, whose window runs to the end of the return day: the
    window still blocks the asset through that day, but the quote
    charges the days between the pickup and return dates, not the
    return day itself.

    ``damage_waiver_percent`` buys the paid damage waiver (LDW): see
    :mod:`kitward.damage_waiver` for the fee and cap terms. Without
    it the reservation carries no waiver and behaves as before.
    """
    checked_actor = require_actor(actor)
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = _checked_window(starts_at, ends_at)
    if not isinstance(note, str):
        raise ValidationError("note must be text", code="bad_text")
    checked_note = optional_text(note, field="note")
    checked_rule = pricing.checked_pricing_rule(pricing_rule)
    waiver_percent = damage_waiver.checked_percent(damage_waiver_percent)
    wanted_assets = _checked_codes(asset_codes, field="asset_code")
    wanted_kits = _checked_codes(kit_codes, field="kit_code")
    if len(wanted_assets) + len(wanted_kits) > _MAX_SELECTION:
        raise ValidationError(
            f"a reservation names at most {_MAX_SELECTION} assets and kits",
            code="selection_too_large",
        )
    if not wanted_assets and not wanted_kits:
        raise ValidationError(
            "a reservation needs at least one asset or kit", code="empty_selection"
        )

    with store.transaction() as conn:
        customer = selection.customer_row(store, checked_customer)
        selected = selection.expand_selection(store, wanted_assets, wanted_kits)
        rates = [int(asset["daily_rate_cents"]) for asset in selected]
        deposits = [int(asset["deposit_cents"]) for asset in selected]
        bands = [pricing.bands_from_row(asset) for asset in selected]
        if quoted_days is None:
            quoted = pricing.quote_window(
                starts_at, ends_at, rates, deposits, rule=checked_rule, bands=bands
            )
        elif checked_rule is not None:
            raise ValidationError(
                "quoted_days cannot combine with a pricing rule", code="bad_quote"
            )
        elif any(band is not None and band.active for band in bands):
            raise ValidationError(
                "quoted_days cannot combine with hourly/half-day rate bands; "
                "a date-only window has no part-day length to price",
                code="bad_quote",
            )
        else:
            quoted = pricing.quote(quoted_days, rates, deposits)
        if quoted["rental_cents"] > _MAX_STORED_INT or quoted["deposit_cents"] > _MAX_STORED_INT:
            raise ValidationError("quoted total is too large to store", code="bad_money")
        waiver_fee = 0
        waiver_cap = 0
        if waiver_percent:
            if quoted["rental_cents"] <= 0 or quoted["deposit_cents"] <= 0:
                raise ValidationError(
                    "a damage waiver needs a positive quoted rental and a "
                    "positive deposit to cap damage at",
                    code="bad_waiver",
                )
            waiver_fee = damage_waiver.fee_cents(quoted["rental_cents"], waiver_percent)
            if waiver_fee <= 0 or quoted["rental_cents"] + waiver_fee > _MAX_STORED_INT:
                raise ValidationError("quoted total is too large to store", code="bad_money")
            waiver_cap = quoted["deposit_cents"]
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, note, created_at, "
            "damage_waiver_percent, damage_waiver_cents, damage_waiver_cap_cents, "
            "pricing_weekend_uplift_percent, pricing_long_threshold_days, "
            "pricing_long_discount_percent, pricing_customer_discount_percent, "
            "pricing_weekend_days, pricing_weekend_timezone) "
            "VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                customer["id"],
                starts_text,
                ends_text,
                quoted["rental_cents"],
                quoted["deposit_cents"],
                checked_note,
                format_instant(utc_now()),
                waiver_percent,
                waiver_fee,
                waiver_cap,
                checked_rule.weekend_uplift_percent if checked_rule else 0,
                checked_rule.long_rental_threshold_days if checked_rule else None,
                checked_rule.long_rental_discount_percent if checked_rule else 0,
                checked_rule.customer_discount_percent if checked_rule else 0,
                ",".join(str(day) for day in checked_rule.weekend_days)
                if checked_rule and checked_rule.weekend_days is not None
                else None,
                checked_rule.weekend_timezone if checked_rule else None,
            ),
        )
        reservation_id = int(cursor.lastrowid or 0)
        for asset, band in zip(selected, bands, strict=True):
            conn.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, "
                "daily_rate_cents, deposit_cents, hourly_rate_cents, "
                "half_day_rate_cents, minimum_hours) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    reservation_id,
                    asset["id"],
                    asset["daily_rate_cents"],
                    asset["deposit_cents"],
                    band.hourly_rate_cents if band else None,
                    band.half_day_rate_cents if band else None,
                    band.minimum_hours if band else None,
                ),
            )
        detail = (
            f"customer {checked_customer}, {len(selected)} asset(s), {starts_text} to {ends_text}"
        )
        if checked_rule is not None:
            detail += (
                f"; pricing base {quoted['base_cents']} cents, weekend uplift "
                f"{quoted['weekend_uplift_cents']} cents, discount "
                f"{quoted['discount_cents']} cents, quoted "
                f"{quoted['rental_cents']} cents"
            )
        if waiver_percent:
            detail += (
                f"; damage waiver {waiver_percent}% fee {waiver_fee} cents cap {waiver_cap} cents"
            )
        store.audit(checked_actor, "reservation.created", "reservation", reservation_id, detail)
        reservation = _reservation_dict(store, reservation_id)
        if checked_rule is not None:
            reservation.update(
                {
                    "days": quoted["days"],
                    "base_cents": quoted["base_cents"],
                    "weekend_uplift_cents": quoted["weekend_uplift_cents"],
                    "weekend_definition": quoted.get("weekend_definition"),
                    "discount_cents": quoted["discount_cents"],
                    "rental_cents": quoted["rental_cents"],
                }
            )
        return reservation


def move_reservation(
    store: Store,
    actor: str,
    reservation_id: int,
    starts_at: datetime,
    ends_at: datetime,
    *,
    quoted_days: int,
) -> dict[str, Any]:
    """Move a confirmed booking to new days on its own booked terms.

    The correction is priced from the old booking's snapshot, never
    from today's catalogue: each line keeps its booked daily rate,
    deposit and rate bands, the stored pricing rule (weekend uplift
    and discounts) prices the new length, and a bought damage waiver
    keeps its percent. Shortening a 10-day booking at 100.00 a day
    to 9 days after the catalogue rate became 130.00 therefore
    quotes 900.00, not 1,170.00. A deposit instalment plan and the
    money paid on it follow the booking. The old booking is cancelled and
    the replacement confirmed in one transaction, so a clash on the
    new days rolls the whole move back and the customer keeps the
    booking they already had.
    """
    checked_actor = require_actor(actor)
    checked_id = _checked_reservation_id(reservation_id)
    starts_text, ends_text = _checked_window(starts_at, ends_at)
    if not isinstance(quoted_days, int) or isinstance(quoted_days, bool) or quoted_days < 1:
        raise ValidationError("quoted_days must be a positive whole number", code="bad_quote")
    with store.transaction() as conn:
        old = store.fetch_one(
            "SELECT customer_id, status, note, damage_waiver_percent, "
            "pricing_weekend_uplift_percent, pricing_long_threshold_days, "
            "pricing_long_discount_percent, pricing_customer_discount_percent, "
            "pricing_weekend_days, pricing_weekend_timezone "
            "FROM reservations WHERE id = ?",
            (checked_id,),
        )
        if old is None:
            raise NotFoundError(f"reservation {checked_id} does not exist")
        if old["status"] != "confirmed":
            raise StateError(
                f"reservation {checked_id} is {old['status']}; only a confirmed "
                "booking can be moved",
                code="not_confirmed",
            )
        lines = store.fetch_all(
            "SELECT asset_id, daily_rate_cents, deposit_cents, hourly_rate_cents, "
            "half_day_rate_cents, minimum_hours FROM reservation_lines "
            "WHERE reservation_id = ? ORDER BY asset_id",
            (checked_id,),
        )
        if not lines:
            raise ValidationError(
                "a reservation needs at least one asset or kit", code="empty_selection"
            )
        try:
            rule = pricing.PricingRule(
                weekend_uplift_percent=int(old["pricing_weekend_uplift_percent"]),
                long_rental_threshold_days=old["pricing_long_threshold_days"],
                long_rental_discount_percent=int(old["pricing_long_discount_percent"]),
                customer_discount_percent=int(old["pricing_customer_discount_percent"]),
                weekend_days=tuple(int(day) for day in str(old["pricing_weekend_days"]).split(","))
                if old["pricing_weekend_days"]
                else None,
                weekend_timezone=old["pricing_weekend_timezone"],
            )
            rates = [int(line["daily_rate_cents"]) for line in lines]
            deposits = [int(line["deposit_cents"]) for line in lines]
            waiver_percent = int(old["damage_waiver_percent"])
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "the stored booking terms could not be read; nothing was moved",
                code="reservation_corrupt",
            ) from exc
        for line in lines:
            pricing.bands_from_row(line)
        rule_stored = bool(
            rule.weekend_uplift_percent
            or rule.long_rental_discount_percent
            or rule.customer_discount_percent
            or rule.long_rental_threshold_days is not None
            or rule.weekend_days is not None
        )
        threshold = rule.long_rental_threshold_days
        quoted_cents = pricing.priced_segment_cents(
            starts_at,
            quoted_days,
            sum(rates),
            rule if rule_stored else None,
            long_discount_earned=threshold is not None and quoted_days >= threshold,
        )
        deposit_cents = sum(deposits)
        if quoted_cents > _MAX_STORED_INT or deposit_cents > _MAX_STORED_INT:
            raise ValidationError("quoted total is too large to store", code="bad_money")
        waiver_fee = 0
        waiver_cap = 0
        if waiver_percent:
            if quoted_cents <= 0 or deposit_cents <= 0:
                raise ValidationError(
                    "a damage waiver needs a positive quoted rental and a "
                    "positive deposit to cap damage at",
                    code="bad_waiver",
                )
            waiver_fee = damage_waiver.fee_cents(quoted_cents, waiver_percent)
            if waiver_fee <= 0 or quoted_cents + waiver_fee > _MAX_STORED_INT:
                raise ValidationError("quoted total is too large to store", code="bad_money")
            waiver_cap = deposit_cents
        cancel_reservation(store, checked_actor, checked_id)
        cursor = conn.execute(
            "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, note, created_at, "
            "damage_waiver_percent, damage_waiver_cents, damage_waiver_cap_cents, "
            "pricing_weekend_uplift_percent, pricing_long_threshold_days, "
            "pricing_long_discount_percent, pricing_customer_discount_percent, "
            "pricing_weekend_days, pricing_weekend_timezone) "
            "VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                old["customer_id"],
                starts_text,
                ends_text,
                quoted_cents,
                deposit_cents,
                old["note"],
                format_instant(utc_now()),
                waiver_percent,
                waiver_fee,
                waiver_cap,
                rule.weekend_uplift_percent,
                rule.long_rental_threshold_days,
                rule.long_rental_discount_percent,
                rule.customer_discount_percent,
                ",".join(str(day) for day in rule.weekend_days)
                if rule.weekend_days is not None
                else None,
                rule.weekend_timezone,
            ),
        )
        new_id = int(cursor.lastrowid or 0)
        for line in lines:
            conn.execute(
                "INSERT INTO reservation_lines(reservation_id, asset_id, "
                "daily_rate_cents, deposit_cents, hourly_rate_cents, "
                "half_day_rate_cents, minimum_hours) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    new_id,
                    line["asset_id"],
                    line["daily_rate_cents"],
                    line["deposit_cents"],
                    line["hourly_rate_cents"],
                    line["half_day_rate_cents"],
                    line["minimum_hours"],
                ),
            )
        # Money paid on account towards the deposit follows the
        # booking: the plan (schedule and payments) moves to the
        # replacement in the same transaction, so checkout asks only
        # for what is still missing, never the whole deposit again.
        # The deposit itself is unchanged by a move, so the plan
        # total still matches the booked deposit.
        conn.execute(
            "UPDATE deposit_instalment_plans SET reservation_id = ? WHERE reservation_id = ?",
            (new_id, checked_id),
        )
        store.audit(
            checked_actor,
            "reservation.moved",
            "reservation",
            new_id,
            f"moved from reservation {checked_id}, {starts_text} to {ends_text}, "
            f"quoted {quoted_cents} cents on the booked terms",
        )
        return confirm_reservation(store, checked_actor, new_id)


def get_reservation(store: Store, reservation_id: int) -> dict[str, Any]:
    """One reservation with its customer code and snapshotted lines."""
    checked_id = _checked_reservation_id(reservation_id)
    return _reservation_dict(store, checked_id)


def list_reservations(
    store: Store, status: str | None = None, customer_code: str | None = None
) -> list[dict[str, Any]]:
    """Reservations in window order, optionally filtered.

    Filtering by an unknown customer code simply matches nothing; the
    caller asked what that customer has booked, and the answer is an
    empty list rather than an error.
    """
    # Hand-checked without rendering the value: an absurd status (a
    # huge integer, an unbounded string) must be refused typed, not
    # crash or echo itself back inside the error message.
    if status is not None and status not in RESERVATION_STATUSES:
        raise ValidationError(
            f"status must be one of {', '.join(RESERVATION_STATUSES)}", code="bad_choice"
        )
    checked_status = status
    checked_customer = (
        require_code(customer_code, field="customer_code") if customer_code is not None else None
    )
    rows = store.fetch_all(
        "SELECT r.id FROM reservations AS r "
        "JOIN customers AS c ON c.id = r.customer_id "
        "WHERE (? IS NULL OR r.status = ?) AND (? IS NULL OR c.code = ?) "
        "ORDER BY r.starts_at, r.id",
        (checked_status, checked_status, checked_customer, checked_customer),
    )
    return [_reservation_dict(store, int(row["id"])) for row in rows]


def find_available_assets(
    store: Store, starts_at: datetime, ends_at: datetime, depot_code: str | None = None
) -> list[dict[str, Any]]:
    """Assets free for the whole window, optionally at one depot.

    An asset is available when its status is ``available`` and nothing
    blocks the window: no overlapping confirmed or fulfilled reservation,
    no overlapping scheduled or in-progress maintenance order and no
    overlapping planned or in-transit transfer. Draft reservations do not
    hide an asset, because a draft is only a quote. An asset still in
    turnaround hides only from a window starting now or in the past; for
    a future window it is listed with a ``turnaround_note`` naming when
    it entered the queue, because cleaning can meet a future promise
    but checkout stays blocked until it is marked ready.
    """
    starts_text, ends_text = _checked_window(starts_at, ends_at)
    depot_id: Any = None
    if depot_code is not None:
        checked_depot = require_code(depot_code, field="depot_code")
        depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (checked_depot,))
        if depot is None:
            raise NotFoundError(f"depot {checked_depot!r} does not exist")
        depot_id = depot["id"]
    rows = store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, "
        "a.deposit_cents, a.replacement_cents, a.serial, "
        "cat.code AS category_code, d.code AS depot_code, "
        "(SELECT q.queued_at FROM turnaround_queue AS q "
        " WHERE q.asset_id = a.id AND q.ready_at IS NULL) AS turnaround_since "
        "FROM assets AS a "
        "JOIN categories AS cat ON cat.id = a.category_id "
        "JOIN depots AS d ON d.id = a.depot_id "
        "WHERE a.status = 'available' "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM turnaround_queue AS q "
        "  WHERE q.asset_id = a.id AND q.ready_at IS NULL AND ? <= ?"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM reservation_lines AS rl "
        "  JOIN reservations AS r ON r.id = rl.reservation_id "
        "  WHERE rl.asset_id = a.id AND r.status IN (?, ?) "
        "  AND r.starts_at < ? AND ? < r.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM maintenance_orders AS m "
        "  WHERE m.asset_id = a.id AND m.status IN (?, ?) "
        "  AND m.starts_at < ? AND ? < m.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM transfers AS t "
        "  WHERE t.asset_id = a.id AND t.status IN (?, ?) "
        "  AND t.starts_at < ? AND ? < t.ends_at"
        ") AND (? IS NULL OR a.depot_id = ?) ORDER BY a.code",
        (
            starts_text,
            format_instant(utc_now()),
            *BLOCKING_RESERVATION_STATUSES,
            ends_text,
            starts_text,
            *BLOCKING_MAINTENANCE_STATUSES,
            ends_text,
            starts_text,
            *BLOCKING_TRANSFER_STATUSES,
            ends_text,
            starts_text,
            depot_id,
            depot_id,
        ),
    )
    for row in rows:
        since = row.pop("turnaround_since")
        if since is not None:
            row["turnaround_since"] = since
            row["turnaround_note"] = f"{row['code']} still in turnaround since {since}"
    return rows
