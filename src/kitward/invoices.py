"""Customer invoices for rentals, derived from the ledger.

An invoice is a document, not a ledger entry: building one writes
nothing, and the tax it shows is not posted back to the rental. The
charge lines, net payments applied, ledger balance and deposit-refunded
total all come from :func:`kitward.ledger.rental_statement`, so the
deposit custody rules (deposits and deposit refunds never settle
charges) are applied exactly once, in the ledger, and an invoice can
never disagree with the statement it was built from.

Invoice numbers are deterministic: ``INV-<issued year>-<rental id>``
with the rental id zero-padded to six digits, for example
``INV-2026-000123``. Rebuilding an invoice for the same rental in the
same year yields the same number; the amounts reflect the ledger at
build time, so an invoice rebuilt after new charges land is a revised
document under the same number, not a new invoice.

Money is integer cents throughout. Tax is charged on a positive
subtotal only: a rental whose adjustments outweigh its charges owes no
tax and is not owed a tax credit by this document.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from kitward.errors import ValidationError
from kitward.invoices_render import render_invoice_csv, render_invoice_text
from kitward.ledger import CHARGE_KINDS, rental_statement
from kitward.money import percent_of
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant

__all__ = ["build_invoice", "render_invoice_csv", "render_invoice_text"]

UTC = timezone.utc

_KIND_LABELS = {
    "rental": "Rental",
    "late": "Late return",
    "damage": "Damage",
    "cleaning": "Cleaning",
    "delivery": "Delivery",
    "other": "Other",
}


def _require_aware(moment: datetime, *, field: str) -> datetime:
    refusal = f"{field} must be an aware datetime with an explicit offset"
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise ValidationError(refusal, code="bad_time")
    try:
        offset = moment.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(refusal, code="bad_time") from exc
    if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(hours=24):
        # No offset is naive in effect, and a non-timedelta or day-wide
        # offset is broken; converting either crashes raw (or silently
        # reads local time) instead of refusing typed.
        raise ValidationError(refusal, code="bad_time")
    if moment.microsecond:
        # Stored instants are second-precision; truncating would move
        # the issued instant (and possibly its year) silently.
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    try:
        return moment.astimezone(UTC)
    except OverflowError as exc:
        # The UTC equivalent leaves the representable range, so the
        # issued instant (and its invoice year) could never be stated.
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc


def _checked_int(value: int, *, field: str, minimum: int, maximum: int | None = None) -> int:
    # Checked by hand: require_int embeds the value in its message, and
    # formatting an integer with thousands of digits raises ValueError.
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < minimum
        or (maximum is not None and value > maximum)
    ):
        raise ValidationError(f"{field} must be a whole number in range", code="bad_int")
    return value


def _customer_block(store: Store, customer_id: int) -> dict[str, Any]:
    row = store.fetch_one("SELECT code, name, contact FROM customers WHERE id = ?", (customer_id,))
    assert row is not None  # the rental's customer exists by foreign key
    return {"code": row["code"], "name": row["name"], "contact": row["contact"]}


def _asset_and_depot_blocks(
    store: Store, reservation_id: int
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = store.fetch_all(
        "SELECT a.code AS asset_code, a.name AS asset_name, "
        "d.code AS depot_code, d.name AS depot_name, d.address AS depot_address "
        "FROM reservation_lines l "
        "JOIN assets a ON a.id = l.asset_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE l.reservation_id = ? ORDER BY a.code",
        (reservation_id,),
    )
    assets = [{"code": row["asset_code"], "name": row["asset_name"]} for row in rows]
    depots: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if row["depot_code"] in seen:
            continue
        seen.add(row["depot_code"])
        depots.append(
            {
                "code": row["depot_code"],
                "name": row["depot_name"],
                "address": row["depot_address"],
            }
        )
    depots.sort(key=lambda depot: depot["code"])
    return assets, depots


def _grouped_lines(charges: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Charges grouped by kind in ledger order, adjustments included.

    Every kind present on the rental gets one line, even when its total
    is negative because an adjustment outweighs the original charge:
    hiding a credit would make the invoice disagree with the ledger.
    The individual charge notes ride along so the printed invoice can
    show why each amount is what it is.
    """
    lines: list[dict[str, Any]] = []
    for kind in CHARGE_KINDS:
        group = [charge for charge in charges if charge["kind"] == kind]
        if not group:
            continue
        lines.append(
            {
                "kind": kind,
                "label": _KIND_LABELS[kind],
                "count": len(group),
                "amount_cents": sum(int(charge["amount_cents"]) for charge in group),
                "notes": [str(charge["note"]) for charge in group if charge["note"]],
            }
        )
    return lines


def build_invoice(
    store: Store,
    rental_id: int,
    tax_percent: int | None = None,
    issued_at: datetime | None = None,
    payment_terms_days: int | None = None,
) -> dict[str, Any]:
    """Build the invoice document for one rental; writes nothing.

    Tax percent and payment terms have no default: ``tax_percent``
    (a whole percent from 0 to 100, applied to a positive subtotal
    with half-away-from-zero rounding; see
    :func:`kitward.money.percent_of`) is the shop's country's rate,
    entered by the shop, and ``payment_terms_days`` is the shop's own
    terms, setting the due date that many days after the rental's
    due instant. Until the shop enters them both read as not set
    (``None``): no tax figure is presented as the shop's rate,
    ``tax_cents`` and ``due_date`` are ``None``, and the total is the
    subtotal before any tax. Unknown rentals are refused by the
    ledger statement lookup.
    """
    rental_id = _checked_int(rental_id, field="rental_id", minimum=1)
    if tax_percent is not None:
        tax_percent = _checked_int(tax_percent, field="tax_percent", minimum=0, maximum=100)
    if payment_terms_days is not None:
        payment_terms_days = _checked_int(
            payment_terms_days, field="payment_terms_days", minimum=0, maximum=365
        )
    issued = _require_aware(issued_at, field="issued_at") if issued_at is not None else utc_now()

    statement = rental_statement(store, rental_id)
    lines = _grouped_lines(statement["charges"])
    subtotal_cents = int(statement["charges_cents"])
    tax_cents = (
        None
        if tax_percent is None
        else percent_of(subtotal_cents, tax_percent)
        if subtotal_cents > 0
        else 0
    )
    total_cents = subtotal_cents + (tax_cents or 0)
    payments_applied_cents = int(statement["payments_cents"])
    deposit_held_cents = int(statement["deposit_held_cents"])
    deposit_refunded_cents = int(statement["deposit_refunded_cents"])
    assets, depots = _asset_and_depot_blocks(store, int(statement["reservation_id"]))
    due_at = parse_instant(str(statement["due_at"]), field="due_at")
    due_date_text: str | None = None
    if payment_terms_days is not None:
        try:
            due_date_text = format_instant(due_at + timedelta(days=payment_terms_days))
        except OverflowError as exc:
            raise ValidationError(
                "the invoice due date runs past the last representable date", code="bad_time"
            ) from exc

    return {
        "invoice_number": f"INV-{issued.year}-{rental_id:06d}",
        "rental_id": rental_id,
        "reservation_id": int(statement["reservation_id"]),
        "status": statement["status"],
        "issued_at": format_instant(issued),
        "due_date": due_date_text,
        "payment_terms_days": payment_terms_days,
        "payment_terms_status": "not set" if payment_terms_days is None else "set",
        "checked_out_at": statement["checked_out_at"],
        "rental_due_at": statement["due_at"],
        "returned_at": statement["returned_at"],
        "customer": _customer_block(store, int(statement["customer_id"])),
        "depots": depots,
        "assets": assets,
        "lines": lines,
        "subtotal_cents": subtotal_cents,
        "adjustments_cents": sum(
            int(charge["amount_cents"])
            for charge in statement["charges"]
            if int(charge["amount_cents"]) < 0
        ),
        "tax_percent": tax_percent,
        "tax_status": "not set" if tax_percent is None else "set",
        "tax_cents": tax_cents,
        "total_cents": total_cents,
        "payments_applied_cents": payments_applied_cents,
        "balance_due_cents": total_cents - payments_applied_cents,
        "ledger_balance_cents": int(statement["balance_cents"]),
        "custody": {
            "deposit_held_cents": deposit_held_cents,
            "deposit_refunded_cents": deposit_refunded_cents,
            # Applied to the balance is spent, not still held; a
            # correction that released it makes it remaining again.
            "deposit_applied_cents": int(statement["deposit_applied_cents"]),
            "deposit_remaining_cents": int(statement["deposit_remaining_cents"]),
            # Refunded beyond what was held, named instead of hidden
            # behind the remaining floor at zero.
            "deposit_over_refunded_cents": int(statement["deposit_over_refunded_cents"]),
        },
    }
