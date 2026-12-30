"""Invoice rendering: fixed-width text and CSV documents.

Rendering is separate from building: a built invoice mapping is
checked for shape before either renderer touches it, stored text is
flattened so it cannot forge invoice rows or drive a terminal, and
CSV cells are neutralised against spreadsheet formula injection.
"""

from __future__ import annotations

import io
import textwrap
from typing import Any

from kitward.csv_rows import write_csv_row
from kitward.errors import ValidationError
from kitward.money import format_money

TEXT_WIDTH = 72
AMOUNT_WIDTH = 16
LABEL_WIDTH = TEXT_WIDTH - AMOUNT_WIDTH


def bad_invoice(message: str) -> ValidationError:
    return ValidationError(message, code="bad_invoice")


def checked_invoice(invoice: dict[str, Any]) -> dict[str, Any]:
    """Refuse anything that is not shaped like a built invoice.

    Presence alone is not enough: a mapping with the right keys but
    wrong nested shapes used to crash the renderers with raw
    ``KeyError``/``TypeError`` instead of the typed refusal.
    """
    if not isinstance(invoice, dict):
        raise bad_invoice("invoice must be a mapping from build_invoice")
    required = (
        "invoice_number",
        "issued_at",
        "due_date",
        "customer",
        "depots",
        "assets",
        "lines",
        "subtotal_cents",
        "tax_percent",
        "tax_cents",
        "total_cents",
        "payments_applied_cents",
        "balance_due_cents",
        "custody",
    )
    missing = [key for key in required if key not in invoice]
    if missing:
        raise bad_invoice(f"invoice is missing fields: {', '.join(missing)}")
    for key in ("invoice_number", "issued_at"):
        if not isinstance(invoice[key], str):
            raise bad_invoice(f"invoice {key} must be text")
    # Tax and payment terms have no default: until the shop enters its
    # country's rate and its own terms they read as not set (None).
    if invoice["due_date"] is not None and not isinstance(invoice["due_date"], str):
        raise bad_invoice("invoice due_date must be text or not set")
    for key in ("tax_percent", "tax_cents"):
        if invoice[key] is not None and (
            isinstance(invoice[key], bool)
            or not isinstance(invoice[key], int)
            or abs(invoice[key]) > 10**18
        ):
            raise bad_invoice(f"invoice {key} must be integer cents in range or not set")
    for key in (
        "subtotal_cents",
        "total_cents",
        "payments_applied_cents",
        "balance_due_cents",
    ):
        # Bounded as well as typed: formatting an integer with thousands
        # of digits raises ValueError inside the renderers.
        if (
            isinstance(invoice[key], bool)
            or not isinstance(invoice[key], int)
            or abs(invoice[key]) > 10**18
        ):
            raise bad_invoice(f"invoice {key} must be integer cents in range")
    customer = invoice["customer"]
    if not isinstance(customer, dict) or not all(
        isinstance(customer.get(key), str) for key in ("code", "name")
    ):
        raise bad_invoice("invoice customer must carry code and name text")
    if customer.get("contact") is not None and not isinstance(customer.get("contact"), str):
        raise bad_invoice("invoice customer contact must be text")
    for key, fields in (("depots", ("code", "name")), ("assets", ("code", "name"))):
        entries = invoice[key]
        if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and all(isinstance(entry.get(field), str) for field in fields)
            for entry in entries
        ):
            raise bad_invoice(f"invoice {key} must be a list of code/name mappings")
    for depot in invoice["depots"]:
        if depot.get("address") is not None and not isinstance(depot.get("address"), str):
            raise bad_invoice("invoice depot address must be text")
    lines = invoice["lines"]
    if not isinstance(lines, list):
        raise bad_invoice("invoice lines must be a list")
    for line in lines:
        if (
            not isinstance(line, dict)
            or not isinstance(line.get("kind"), str)
            or not isinstance(line.get("label"), str)
            or isinstance(line.get("amount_cents"), bool)
            or not isinstance(line.get("amount_cents"), int)
            or abs(line["amount_cents"]) > 10**18
            or not isinstance(line.get("notes"), list)
            or not all(isinstance(note, str) for note in line["notes"])
        ):
            raise bad_invoice("invoice lines must carry kind, label, amount and notes")
    custody = invoice["custody"]
    if not isinstance(custody, dict) or not all(
        isinstance(custody.get(key), int)
        and not isinstance(custody.get(key), bool)
        and abs(custody[key]) <= 10**18
        for key in ("deposit_held_cents", "deposit_refunded_cents", "deposit_remaining_cents")
    ):
        raise bad_invoice("invoice custody must carry integer cent figures")
    return invoice


def flat(text: str) -> str:
    """One printable line: stored text must not forge invoice rows.

    Non-printable characters (terminal escape sequences included) become
    spaces, so a stored name cannot drive the reader's terminal either.
    """
    cleaned = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(cleaned.split())


def csv_safe(text: str) -> str:
    """Neutralise spreadsheet formula injection in a text cell."""
    stripped = text.lstrip(" \t\r\n")
    if text[:1] in ("\t", "\r") or (stripped and stripped[0] in "=+-@"):
        return "'" + text
    return text


def amount_row(label: str, cents: int) -> str:
    return f"{label:<{LABEL_WIDTH}}{format_money(cents):>{AMOUNT_WIDTH}}"


def render_invoice_text(invoice: dict[str, Any]) -> str:
    """Render an invoice as fixed-width plain text, money right-aligned.

    Charge notes wrap under their line so a long explanation never
    pushes the amount column out of alignment.
    """
    invoice = checked_invoice(invoice)
    customer = invoice["customer"]
    out: list[str] = [
        "INVOICE",
        f"Number: {flat(invoice['invoice_number'])}",
        f"Issued: {flat(invoice['issued_at'])}",
        "Due:    not set (enter your payment terms with --terms-days)"
        if invoice["due_date"] is None
        else f"Due:    {flat(invoice['due_date'])}",
        "",
        "Customer",
        f"  {flat(customer['name'])} ({flat(customer['code'])})",
    ]
    if customer.get("contact"):
        out.append(f"  {flat(customer['contact'])}")
    out.append("")
    out.append("Depot" if len(invoice["depots"]) == 1 else "Depots")
    for depot in invoice["depots"]:
        out.append(f"  {flat(depot['name'])} ({flat(depot['code'])})")
        if depot.get("address"):
            out.append(f"  {flat(depot['address'])}")
    out.append("")
    out.append("Equipment")
    for asset in invoice["assets"]:
        out.append(f"  {flat(asset['code'])}  {flat(asset['name'])}")
    out.append("")
    out.append("-" * TEXT_WIDTH)
    for line in invoice["lines"]:
        out.append(amount_row(flat(line["label"]), int(line["amount_cents"])))
        for note in line["notes"]:
            out.extend(
                textwrap.wrap(
                    flat(note),
                    width=TEXT_WIDTH - 4,
                    initial_indent="    ",
                    subsequent_indent="    ",
                )
            )
    out.append("-" * TEXT_WIDTH)
    out.append(amount_row("Subtotal", int(invoice["subtotal_cents"])))
    if invoice["tax_percent"] is None:
        out.append(
            f"{'Tax (not set — enter your country rate)':<{LABEL_WIDTH}}{'not set':>{AMOUNT_WIDTH}}"
        )
    else:
        out.append(amount_row(f"Tax ({invoice['tax_percent']}%)", int(invoice["tax_cents"])))
    out.append(amount_row("Total", int(invoice["total_cents"])))
    out.append(amount_row("Payments applied", -int(invoice["payments_applied_cents"])))
    out.append(amount_row("Balance due", int(invoice["balance_due_cents"])))
    custody = invoice["custody"]
    out.append("")
    out.append("Deposit custody (not applied to the balance above)")
    out.append(amount_row("  Deposit held", int(custody["deposit_held_cents"])))
    out.append(amount_row("  Deposit refunded", -int(custody["deposit_refunded_cents"])))
    applied = int(custody.get("deposit_applied_cents", 0))
    if applied:
        out.append(amount_row("  Deposit applied", -applied))
    out.append(amount_row("  Deposit remaining", int(custody["deposit_remaining_cents"])))
    over_refunded = int(custody.get("deposit_over_refunded_cents", 0))
    if over_refunded:
        out.append(amount_row("  Deposit over-refunded", over_refunded))
    return "\n".join(out) + "\n"


def render_invoice_csv(invoice: dict[str, Any]) -> str:
    """Render an invoice as CSV: one row per line, total and custody figure.

    Amounts appear both as exact integer cents and as a decimal string
    so a spreadsheet import never has to re-derive one from the other.
    """
    invoice = checked_invoice(invoice)
    buffer = io.StringIO()
    write_csv_row(buffer, ["section", "kind", "description", "amount_cents", "amount"])

    def row(section: str, kind: str, description: str, cents: int) -> None:
        write_csv_row(
            buffer,
            [
                csv_safe(section),
                csv_safe(kind),
                csv_safe(description),
                cents,
                format_money(cents),
            ],
        )

    for line in invoice["lines"]:
        row("charge", line["kind"], line["label"], int(line["amount_cents"]))
    row("total", "subtotal", "Subtotal", int(invoice["subtotal_cents"]))
    if invoice["tax_percent"] is None:
        write_csv_row(buffer, ["total", "tax", "Tax (not set)", "", "not set"])
    else:
        row("total", "tax", f"Tax ({invoice['tax_percent']}%)", int(invoice["tax_cents"]))
    row("total", "total", "Total", int(invoice["total_cents"]))
    row(
        "total",
        "payments_applied",
        "Payments applied",
        -int(invoice["payments_applied_cents"]),
    )
    row("total", "balance_due", "Balance due", int(invoice["balance_due_cents"]))
    custody = invoice["custody"]
    row("custody", "deposit_held", "Deposit held", int(custody["deposit_held_cents"]))
    row(
        "custody",
        "deposit_refunded",
        "Deposit refunded",
        -int(custody["deposit_refunded_cents"]),
    )
    applied = int(custody.get("deposit_applied_cents", 0))
    if applied:
        row("custody", "deposit_applied", "Deposit applied", -applied)
    row(
        "custody",
        "deposit_remaining",
        "Deposit remaining",
        int(custody["deposit_remaining_cents"]),
    )
    over_refunded = int(custody.get("deposit_over_refunded_cents", 0))
    if over_refunded:
        row("custody", "deposit_over_refunded", "Deposit over-refunded", over_refunded)
    return buffer.getvalue()
