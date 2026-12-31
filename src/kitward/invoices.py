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
same year yields the same number. With ``issued_at`` given the amounts
are the ledger as of that moment — charges, payments and deposit
movements recorded later do not move a sent invoice's figures — so
rebuilding it with its original issue instant reproduces the sent
document; without it the amounts reflect the full ledger at build
time.

Money is integer cents throughout. Tax is charged on the charges
recorded as taxed (an addition carries its tax or it does not; a late
fee recorded untaxed stays untaxed), floored at zero: a rental whose
taxed adjustments outweigh its taxed charges owes no tax and is not
owed a tax credit by this document. Charges written before the taxed
answer was recorded carry no answer and keep their historical reading
on this document, taxed with the subtotal.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.errors import ValidationError
from kitward.invoices_render import render_invoice_csv, render_invoice_text
from kitward.ledger import CHARGE_KINDS, rental_statement
from kitward.ledger_rows import (
    frozen_rental_identity,
    frozen_rental_tax_percent,
    frozen_rental_terms_days,
)
from kitward.money import percent_of
from kitward.store import Store, utc_now
from kitward.timeparse import UTC as UTC
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import checked_id, require_aware

__all__ = ["build_invoice", "render_invoice_csv", "render_invoice_text"]


_KIND_LABELS = {
    "rental": "Rental",
    "late": "Late return",
    "damage": "Damage",
    "cleaning": "Cleaning",
    "delivery": "Delivery",
    "other": "Other",
}


def _require_aware(moment: datetime, *, field: str) -> datetime:
    # Fractional seconds are refused before the range check, as they
    # always were here: truncating would move the issued instant (and
    # possibly its year) silently.
    checked = require_aware(moment, field=field, fractional_before_range=True)
    return checked.astimezone(UTC)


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

    Tax percent, payment terms, shop name and timezone come from
    the figures frozen with the rental at checkout, the same ones
    the screen reads: with no ``tax_percent`` given the frozen rate
    is the invoice's rate, and a ``tax_percent`` different from the
    frozen rate is refused naming the frozen rate, so the command
    can never reprint the document at another rate. Only a rental
    with nothing frozen reads as not set (``None``): no tax figure
    is presented as the shop's rate, ``tax_cents`` and ``due_date``
    are ``None``, and the total is the subtotal before any tax.
    Unknown rentals are refused by the ledger statement lookup.
    """
    rental_id = checked_id(rental_id, field="rental_id")
    if tax_percent is not None:
        tax_percent = _checked_int(tax_percent, field="tax_percent", minimum=0, maximum=100)
    if payment_terms_days is not None:
        payment_terms_days = _checked_int(
            payment_terms_days, field="payment_terms_days", minimum=0, maximum=365
        )
    issued = _require_aware(issued_at, field="issued_at") if issued_at is not None else utc_now()
    frozen_tax = frozen_rental_tax_percent(store, rental_id)
    if tax_percent is not None and frozen_tax is not None and tax_percent != frozen_tax:
        raise ValidationError(
            f"tax percent {tax_percent} differs from the {frozen_tax}% frozen "
            "with this rental; the invoice carries the frozen rate",
            code="tax_percent_frozen",
        )
    if tax_percent is None:
        tax_percent = frozen_tax
    if payment_terms_days is None:
        payment_terms_days = frozen_rental_terms_days(store, rental_id)
    shop_name, shop_timezone = frozen_rental_identity(store, rental_id)

    statement = rental_statement(store, rental_id, as_of=issued if issued_at is not None else None)
    lines = _grouped_lines(statement["charges"])
    subtotal_cents = int(statement["charges_cents"])
    taxable_cents = sum(
        int(charge["amount_cents"])
        for charge in statement["charges"]
        if charge.get("taxable") is None or int(charge["taxable"]) == 1
    )
    tax_cents = (
        None
        if tax_percent is None
        else percent_of(taxable_cents, tax_percent)
        if taxable_cents > 0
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
        "shop_name": shop_name,
        "shop_timezone": shop_timezone,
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
