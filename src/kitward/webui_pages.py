"""The one-page rental day: every step of a short rental day, in order.

One screen a clerk works top to bottom: shop setup, depot/category/asset,
CSV import previewed before anything is applied, a booking created at the
counter, reservations with only the actions valid for each one's state,
then balances and backup/restore.
This module only renders; every form posts to the web layer, which owns
the writes. Nothing is silently defaulted: an unconfigured shop shows
empty setup fields, and no invoice tax or payment terms appear until the
shop has actually been set up with them. Money is shown with
:func:`kitward.money.format_money`, with the shop's currency code beside
it once configured. All user text is escaped before it reaches the page.
Instants are stored in UTC, but every booking, checkout, due, return
and invoice time on the page is shown in the shop's configured timezone, labelled
with its name, matching the shop time the forms take.
"""

from __future__ import annotations

import html
import sqlite3
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.deposit_balance import checkout_deposit_position, deposit_balance
from kitward.errors import EnvironmentError_, KitwardError
from kitward.invoices import build_invoice
from kitward.ledger import deposit_applied_positions
from kitward.money import format_money, percent_of
from kitward.store import Store
from kitward.timeparse import parse_instant

__all__ = ["render_day", "shop_time_text"]

_STYLE = """
body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 62rem;
  padding: 0 1rem; line-height: 1.45; }
section { border-top: 2px solid #888; margin-top: 2rem; padding-top: .5rem; }
form { display: inline-block; vertical-align: top; margin: .5rem 1.5rem .5rem 0; }
label { display: block; margin: .35rem 0; }
input, select { margin-left: .4rem; }
table { border-collapse: collapse; margin: .5rem 0; }
th, td { border: 1px solid #bbb; padding: .25rem .6rem; text-align: left; }
article { border: 1px solid #bbb; border-radius: .4rem; margin: .8rem 0;
  padding: .6rem 1rem; }
pre { background: #f4f4f4; overflow-x: auto; padding: .6rem; }
.message { background: #e7f4e7; padding: .6rem 1rem; }
.error { background: #fbe7e7; padding: .6rem 1rem; }
.hint { color: #555; font-size: .9em; }
"""


def _esc(value: object) -> str:
    """Escape any value for HTML text or a quoted attribute."""
    return html.escape("" if value is None else str(value), quote=True)


def _form(action: str, token: str, *, multipart: bool = False) -> str:
    """Open a POST form; every form on the page carries the token."""
    enctype = ' enctype="multipart/form-data"' if multipart else ""
    return (
        f'<form method="post" action="{_esc(action)}"{enctype}>'
        f'<input type="hidden" name="token" value="{_esc(token)}">'
    )


def _hidden(name: str, value: object) -> str:
    return f'<input type="hidden" name="{_esc(name)}" value="{_esc(value)}">'


def _input(
    name: str,
    label: str,
    value: object = "",
    *,
    required: bool = False,
    kind: str = "text",
    extra: str = "",
) -> str:
    req = " required" if required else ""
    return (
        f'<label>{_esc(label)} <input type="{kind}" name="{_esc(name)}" '
        f'value="{_esc(value)}"{req}{extra}></label>'
    )


def _money_input(name: str, label: str, value: object = "", *, required: bool = True) -> str:
    """A decimal money field, e.g. 25 or 25.50; never cents."""
    return _input(
        name,
        label,
        value,
        required=required,
        extra=' inputmode="decimal" pattern="[0-9]+(\\.[0-9]{1,2})?"'
        ' title="A decimal amount, for example 25.50"',
    )


def _money(cents: int, currency: str) -> str:
    amount = format_money(cents)
    return f"{amount} {_esc(currency)}" if currency else amount


def _zone(tz_name: str) -> ZoneInfo | None:
    """The shop's zone, or None when setup has not named a real one."""
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def shop_time_text(value: object, tz_name: str) -> str:
    """A stored UTC instant as shop time, labelled with the timezone.

    The forms take shop time, so the page shows shop time back: a
    checkout typed as 09:00 in Africa/Cairo is stored as 07:00Z and
    shown as ``09:00 Africa/Cairo``, never as the stored text the
    operator would have to convert in their head. Storage is not
    touched. Without a readable configured timezone the stored UTC
    text is labelled as such, and a value that is not a stored
    instant is labelled unreadable — neither is passed off as shop
    time the operator can trust.
    """
    text = "" if value is None else str(value)
    if not text:
        return text
    zone = _zone(tz_name)
    if zone is None:
        return f"{text} (stored UTC; shop timezone not set or unreadable)"
    try:
        moment = parse_instant(text).astimezone(zone)
    except KitwardError:
        return f"unreadable stored time: {text}"
    shown = moment.strftime("%Y-%m-%d %H:%M")
    if moment.second:
        shown += moment.strftime(":%S")
    return f"{shown} {tz_name}"


def _shop_day(value: object, tz_name: str) -> str:
    """The shop-time calendar day of a stored instant, for form fields."""
    text = str(value)
    zone = _zone(tz_name)
    if zone is None:
        return text[:10]
    try:
        return parse_instant(text).astimezone(zone).date().isoformat()
    except KitwardError:
        return text[:10]


def _get(source: Any, *names: str, default: Any = None) -> Any:
    """Read the first present key/attribute among ``names``."""
    for name in names:
        if isinstance(source, dict) and source.get(name) is not None:
            return source[name]
        if not isinstance(source, dict) and getattr(source, name, None) is not None:
            return getattr(source, name)
    return default


def _settings(store: Store) -> dict[str, Any] | None:
    """Shop settings from the web layer, or the table directly.

    The import is lazy: the web layer imports this module to render, so
    importing it back at module level would be a cycle. When the web
    layer is not there yet, the ``shop_settings`` table is read as-is.
    """
    raw: Any = None
    try:
        from kitward.webui import ensure_tables, shop_settings

        ensure_tables(store)
        raw = shop_settings(store)
    except (ImportError, AttributeError):
        try:
            raw = store.fetch_one("SELECT * FROM shop_settings LIMIT 1")
        except sqlite3.Error as error:
            # No table yet is an unconfigured shop; any other read
            # failure must surface, not pose as "not set up yet".
            if "no such table" not in str(error):
                raise
            raw = None
    if raw is None:
        return None
    return {
        "name": _get(raw, "name", "shop_name", default=""),
        "timezone": _get(raw, "timezone", "time_zone", "tz", default=""),
        "currency": _get(raw, "currency", "currency_code", default=""),
        "tax_percent": _get(raw, "tax_percent", "tax_rate_percent", default=""),
        "terms_days": _get(raw, "terms_days", "payment_terms_days", "terms", default=""),
    }


def _whole(value: Any, *, low: int, high: int) -> int | None:
    """Parse a stored whole number in range, or None when it is not one."""
    if isinstance(value, bool):
        return None
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if low <= number <= high else None


def _setup_section(settings: dict[str, Any] | None, token: str) -> str:
    values = settings or {}
    configured = settings is not None and all(
        str(values.get(key, "")).strip()
        for key in ("name", "timezone", "currency", "tax_percent", "terms_days")
    )
    if configured:
        intro = (
            f"<p>Shop: <strong>{_esc(values['name'])}</strong> "
            f"({_esc(values['timezone'])}, {_esc(values['currency'])}, "
            f"tax {_esc(values['tax_percent'])}%, payment terms "
            f"{_esc(values['terms_days'])} days). Change any field and "
            "save to update it. A new tax percent applies to rentals "
            "checked out from then on; invoices already issued keep "
            "the rate they were issued at. Currency cannot change "
            "once rentals exist, so issued invoices are never "
            "relabelled at the same amounts.</p>"
        )
    else:
        intro = (
            "<p>The shop is not set up yet. Fill in every field; nothing is assumed for you.</p>"
        )
    return (
        "<section><h2>1. Shop setup</h2>"
        + intro
        + _form("/setup", token)
        + _input("name", "Shop name", values.get("name", ""), required=True)
        + _input(
            "timezone",
            "Timezone (IANA name, e.g. Africa/Cairo)",
            values.get("timezone", ""),
            required=True,
        )
        + _input(
            "currency", "Currency (ISO code, e.g. EGP)", values.get("currency", ""), required=True
        )
        + _input(
            "tax_percent",
            "Tax percent",
            values.get("tax_percent", ""),
            required=True,
            kind="number",
            extra=' min="0" max="100" step="1"',
        )
        + _input(
            "terms_days",
            "Payment terms (days)",
            values.get("terms_days", ""),
            required=True,
            kind="number",
            extra=' min="0" max="365" step="1"',
        )
        + '<button type="submit">Save shop setup</button></form></section>'
    )


def _options(rows: list[dict[str, Any]], selected: str = "") -> str:
    return "".join(
        f'<option value="{_esc(row["code"])}"'
        f"{' selected' if str(row['code']) == selected else ''}>"
        f"{_esc(row['code'])} — {_esc(row['name'])}</option>"
        for row in rows
    )


def _registry_section(
    store: Store, token: str, currency: str, asset_values: Mapping[str, str] | None = None
) -> str:
    # A refused asset submission comes back with what was typed, so the
    # clerk corrects the one wrong field instead of retyping the form.
    typed = asset_values or {}
    depots = store.fetch_all(
        "SELECT code, name, address FROM depots WHERE active = 1 ORDER BY code"
    )
    categories = store.fetch_all("SELECT code, name FROM categories ORDER BY code")
    parts = ["<section><h2>2. Depot, category and asset</h2>"]
    parts.append(
        _form("/depot", token)
        + "<h3>Add a depot</h3>"
        + _input("code", "Depot code", required=True)
        + _input("name", "Depot name", required=True)
        + _input("address", "Address")
        + '<button type="submit">Add depot</button></form>'
    )
    parts.append(
        _form("/category", token)
        + "<h3>Add a category</h3>"
        + _input("code", "Category code", required=True)
        + _input("name", "Category name", required=True)
        + '<button type="submit">Add category</button></form>'
    )
    if depots:
        listed = ", ".join(f"{row['code']} ({row['name']})" for row in depots)
        parts.append(f"<p>Depots: {_esc(listed)}</p>")
    if categories:
        listed = ", ".join(f"{row['code']} ({row['name']})" for row in categories)
        parts.append(f"<p>Categories: {_esc(listed)}</p>")
    if depots and categories:
        hint = f" in {_esc(currency)}" if currency else ""
        parts.append(
            _form("/asset", token)
            + "<h3>Add an asset</h3>"
            + _input("code", "Asset code", typed.get("code", ""), required=True)
            + _input("name", "Asset name", typed.get("name", ""), required=True)
            + '<label>Category <select name="category_code" required>'
            + _options(categories, typed.get("category_code", ""))
            + "</select></label>"
            + '<label>Depot <select name="depot_code" required>'
            + _options(depots, typed.get("depot_code", ""))
            + "</select></label>"
            + _input("serial", "Serial (optional)", typed.get("serial", ""))
            + _money_input("daily_rate", f"Daily rate{hint}", typed.get("daily_rate", ""))
            + _money_input("deposit", f"Deposit{hint}", typed.get("deposit", ""))
            + _money_input("replacement", f"Replacement value{hint}", typed.get("replacement", ""))
            + '<button type="submit">Add asset</button></form>'
        )
    else:
        missing = [
            label for label, rows in (("a depot", depots), ("a category", categories)) if not rows
        ]
        parts.append(
            f"<p>Add {' and '.join(missing)} first; the asset form appears once both exist.</p>"
        )
    parts.append("</section>")
    return "".join(parts)


def _customer_form(
    token: str, currency: str, tz_name: str, values: Mapping[str, str] | None = None
) -> str:
    typed = values or {}
    hint = f" in {_esc(currency)}" if currency else ""
    checked = " checked" if typed.get("blocked") == "true" else ""
    return (
        _form("/customer", token)
        + "<h3>Add a customer</h3>"
        + _input("code", "Customer code", typed.get("code", ""), required=True)
        + _input("name", "Customer name", typed.get("name", ""), required=True)
        + _input("contact", "Contact (optional)", typed.get("contact", ""))
        + _money_input(
            "credit_limit",
            f"Credit limit{hint} (blank or 75 means 75.00; 0 means no credit)",
            typed.get("credit_limit", ""),
            required=False,
        )
        + f'<label><input type="checkbox" name="blocked" value="true"{checked}> '
        "Blocked (cannot book or check out)</label>"
        + f'<p class="hint">Added customers are listed with the shop '
        f"time they were created ({_esc(tz_name) if tz_name else 'shop timezone'}).</p>"
        + '<button type="submit">Add customer</button></form>'
    )


def _customer_list(store: Store, currency: str, tz_name: str) -> str:
    try:
        rows = store.fetch_all(
            "SELECT code, name, contact, credit_limit_cents, blocked, created_at "
            "FROM customers ORDER BY code"
        )
    except sqlite3.Error as exc:
        raise KitwardError(
            "customers could not be read from the database; this is a read "
            "error, not an empty shop",
            code="customer_read_failed",
        ) from exc
    if not rows:
        return "<p>No customers yet.</p>"
    items = []
    for row in rows:
        limit = int(row["credit_limit_cents"])
        credit = _money(limit, currency) if limit else "no credit"
        blocked = ", blocked" if row["blocked"] else ""
        contact = f", {_esc(row['contact'])}" if row["contact"] else ""
        items.append(
            f"<li>{_esc(row['code'])} — {_esc(row['name'])}{contact}, "
            f"credit limit {credit}{blocked}, added "
            f"{_esc(shop_time_text(row['created_at'], tz_name))}</li>"
        )
    return "<p>Customers:</p><ul>" + "".join(items) + "</ul>"


def _import_form(kind: str, title: str, columns: str, token: str) -> str:
    parts = [
        _form(f"/import/{kind}/preview", token, multipart=True),
        f"<h3>{_esc(title)}</h3>",
        f'<p class="hint">CSV columns: {_esc(columns)}</p>',
        '<label>CSV file <input type="file" name="file" accept=".csv,text/csv" required></label>',
        '<label>File encoding <select name="encoding" required>'
        '<option value="utf-8">UTF-8</option>'
        '<option value="windows-1256">Windows-1256 (Arabic)</option>'
        "</select></label>",
    ]
    if kind == "bookings":
        parts.append(
            _input(
                "date_format", "Date format in the file (e.g. %Y-%m-%d or %d/%m/%Y)", required=True
            )
        )
    parts.append('<button type="submit">Preview import</button></form>')
    return "".join(parts)


def _preview_block(preview: Any, token: str) -> str:
    kind = str(_get(preview, "kind", "table", default="")).strip().lower()
    kind = {"customer": "customers", "booking": "bookings"}.get(kind, kind)
    parts = [f"<h3>Import preview{': ' + _esc(kind) if kind else ''}</h3>"]
    filename = _get(preview, "filename", "file_name")
    if filename:
        parts.append(f"<p>File: {_esc(filename)}</p>")
    lines = _get(preview, "first_lines", "lines", "head", "preview_lines", "sample")
    if isinstance(lines, str):
        lines = lines.splitlines()
    if lines:
        shown = "\n".join(str(line) for line in list(lines)[:20])
        parts.append(f"<p>First lines of the file:</p><pre>{_esc(shown)}</pre>")
    result = _get(preview, "result", "counts", "summary", default={}) or {}
    counts = [
        (key, _get(result, key, default=_get(preview, key)))
        for key in ("total", "rows", "valid", "imported", "booked", "created", "skipped", "failed")
    ]
    counts = [(key, value) for key, value in counts if value is not None]
    if counts:
        rows = "".join(
            f"<tr><th>{_esc(key)}</th><td>{_esc(value)}</td></tr>" for key, value in counts
        )
        parts.append(f"<table>{rows}</table>")
    errors = _get(result, "errors", default=_get(preview, "errors", default=[])) or []
    if errors:
        rows = ""
        for entry in errors:
            if isinstance(entry, dict):
                row = _get(entry, "row", "row_number", "line", default="")
                text = _get(entry, "message", "error", "detail", default=entry)
                code = _get(entry, "code")
                shown = f"{text} ({code})" if code else str(text)
            else:
                row, shown = "", str(entry)
            rows += f"<tr><td>{_esc(row)}</td><td>{_esc(shown)}</td></tr>"
        parts.append(
            "<p>Rows that would not be imported:</p>"
            f"<table><tr><th>Row</th><th>Problem</th></tr>{rows}</table>"
        )
    else:
        parts.append("<p>No row errors.</p>")
    can_apply = bool(_get(preview, "can_apply", "apply_allowed", "ready", default=False))
    if can_apply and kind in ("customers", "bookings"):
        carry = "".join(
            _hidden(field, value)
            for field in (
                "preview_id",
                "staged_id",
                "encoding",
                "date_format",
                "filename",
                "content",
                "text",
                "data",
                "csv_text",
            )
            if (value := _get(preview, field)) not in (None, "")
        )
        parts.append(
            _form(f"/import/{kind}/apply", token)
            + carry
            + '<button type="submit">Apply this import</button></form>'
        )
    else:
        parts.append("<p>Nothing would be applied</p>")
    return "".join(parts)


def _booking_section(
    store: Store,
    *,
    token: str,
    currency: str,
    tz_name: str,
    values: Mapping[str, str] | None = None,
) -> str:
    """Create and confirm one booking at the counter.

    The form only collects the customer, the assets and the days; the
    web layer hands them to the same reservation service the CLI and
    the bookings import use, so the quote, the deposit snapshot and
    every clash check are the existing ones. A refused booking comes
    back with what was typed, like a refused asset.
    """
    typed = values or {}
    try:
        customers = store.fetch_all("SELECT code, name, blocked FROM customers ORDER BY code")
        assets = store.fetch_all(
            "SELECT a.code, a.name, a.status, a.daily_rate_cents, "
            "a.deposit_cents, d.code AS depot_code FROM assets a "
            "JOIN depots d ON d.id = a.depot_id ORDER BY a.code"
        )
    except sqlite3.Error as error:
        # A register that cannot be read is not an empty register:
        # showing "no customers yet" here would send the clerk to
        # re-import people who are already on file.
        raise EnvironmentError_(
            "the customers and assets could not be read, so the booking "
            "form cannot be shown; this is a database read error, not an "
            f"empty shop ({error})",
            code="booking_read_failed",
        ) from error
    parts = ["<section><h2>4. Create a booking</h2>"]
    if not customers or not assets:
        missing = [
            label
            for label, rows in (
                ("a customer (import customers in step 3)", customers),
                ("an asset (add one in step 2)", assets),
            )
            if not rows
        ]
        parts.append(
            f"<p>Add {' and '.join(missing)} first; the booking "
            "form appears once both exist.</p></section>"
        )
        return "".join(parts)
    chosen = {code for code in typed.get("asset_codes", "").replace(",", " ").split()}
    chosen |= {code for code in typed.get("asset_code", "").replace(",", " ").split()}
    shop_time = f"shop time, {tz_name}" if tz_name else "shop time"
    options = "".join(
        f'<option value="{_esc(row["code"])}"'
        f"{' selected' if str(row['code']) == typed.get('customer_code', '') else ''}>"
        f"{_esc(row['code'])} — {_esc(row['name'])}"
        f"{' (blocked)' if row['blocked'] else ''}</option>"
        for row in customers
    )
    boxes = ""
    for row in assets:
        unavailable = str(row["status"]) in ("retired", "lost")
        boxes += (
            f'<label><input type="checkbox" name="asset_codes" '
            f'value="{_esc(row["code"])}"'
            f"{' checked' if str(row['code']) in chosen else ''}"
            f"{' disabled' if unavailable else ''}> "
            f"{_esc(row['code'])} — {_esc(row['name'])} at "
            f"{_esc(row['depot_code'])}: "
            f"{_money(int(row['daily_rate_cents']), currency)} a day, deposit "
            f"{_money(int(row['deposit_cents']), currency)}"
            f"{'' if row['status'] == 'available' else ' (' + _esc(row['status']) + ')'}"
            "</label>"
        )
    parts.append(
        _form("/booking", token) + f'<p class="hint">Days are {shop_time}. The return day is '
        "included in the booking and the hire is charged for the days "
        "between the two dates, as in the bookings import. The booking "
        "is confirmed straight away: a clash with another booking, "
        "maintenance or a transfer is refused with its reason and "
        "nothing is booked.</p>"
        + '<label>Customer <select name="customer_code" required>'
        + options
        + "</select></label>"
        + "<fieldset><legend>Assets</legend>"
        + boxes
        + "</fieldset>"
        + _input(
            "starts_on",
            f"Start day ({shop_time})",
            typed.get("starts_on", ""),
            required=True,
            kind="date",
        )
        + _input(
            "ends_on",
            f"Return day ({shop_time})",
            typed.get("ends_on", ""),
            required=True,
            kind="date",
        )
        + _input("note", "Note (optional)", typed.get("note", ""))
        + '<button type="submit">Create and confirm booking</button></form>'
        + "</section>"
    )
    return "".join(parts)


def _add(totals: dict[int, int], key: int, amount: int) -> None:
    totals[key] = totals.get(key, 0) + amount


def _ledger_maps(store: Store) -> dict[str, dict[int, int]]:
    """Per-rental and per-customer money, summed in Python.

    Deposits held and deposit refunds are custody money: they never
    settle charges, so they stay out of every balance here, exactly as
    in the ledger. Ordinary refunds do move the balance. Deposit kept
    against the balance is no longer still held, and a correction that
    released it makes it refundable again; ``deposit_adjustment_*``
    carries that difference so remaining/held agree with the ledger.
    """
    maps: dict[str, dict[int, int]] = {
        name: {}
        for name in (
            "charges_rental",
            "charges_customer",
            "paid_rental",
            "paid_customer",
            "refunded_rental",
            "refunded_customer",
            "held_customer",
            "applied_rental",
            "deposit_adjustment_rental",
            "deposit_adjustment_customer",
        )
    }
    for row in store.fetch_all(
        "SELECT r.customer_id AS customer_id, ch.rental_id AS rental_id, "
        "ch.amount_cents AS amount_cents FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id"
    ):
        _add(maps["charges_rental"], int(row["rental_id"]), int(row["amount_cents"]))
        _add(maps["charges_customer"], int(row["customer_id"]), int(row["amount_cents"]))
    # Account counter sales with no rental are owed like charges, as
    # customer_balances counts them; rental sales sit in charges above.
    for row in store.fetch_all(
        "SELECT customer_id, total_cents FROM consumable_sales "
        "WHERE settlement = 'account' AND charge_id IS NULL "
        "AND customer_id IS NOT NULL"
    ):
        _add(maps["charges_customer"], int(row["customer_id"]), int(row["total_cents"]))
    for row in store.fetch_all(
        "SELECT customer_id, rental_id, kind, note, amount_cents FROM payments"
    ):
        amount, customer_id, rental_id = (
            int(row["amount_cents"]),
            int(row["customer_id"]),
            row["rental_id"],
        )
        if row["kind"] == "refund" and str(row["note"]).lower().startswith("deposit refund"):
            _add(maps["refunded_customer"], customer_id, amount)
            if rental_id is not None:
                _add(maps["refunded_rental"], int(rental_id), amount)
            continue
        if row["kind"] == "refund":
            settled = -amount
        elif row["kind"] in ("payment", "writeoff"):
            settled = amount
        else:  # a deposit taken at the counter settles nothing
            continue
        _add(maps["paid_customer"], customer_id, settled)
        if rental_id is not None:
            _add(maps["paid_rental"], int(rental_id), settled)
    positions = deposit_applied_positions(store)
    for rental_id, (applied, adjustment) in positions.items():
        maps["applied_rental"][rental_id] = applied
        maps["deposit_adjustment_rental"][rental_id] = adjustment
    for row in store.fetch_all(
        "SELECT r.customer_id AS customer_id, rt.id AS rental_id, "
        "rt.deposit_held_cents AS held "
        "FROM rentals rt JOIN reservations r ON r.id = rt.reservation_id"
    ):
        _add(maps["held_customer"], int(row["customer_id"]), int(row["held"]))
        _add(
            maps["deposit_adjustment_customer"],
            int(row["customer_id"]),
            positions.get(int(row["rental_id"]), (0, 0))[1],
        )
    return maps


def _tax_cents(charges_cents: int, tax_percent: int | None) -> int:
    """Tax on one rental's charges, as its invoice computes it."""
    if tax_percent is None or charges_cents <= 0:
        return 0
    return percent_of(charges_cents, tax_percent)


def _frozen_tax(store: Store) -> dict[int, int]:
    """Tax rate each rental's invoice was issued at, by rental id.

    A rental missing here has not been pinned yet and is taxed at the
    shop's current rate; once pinned, a shop rate change leaves its
    invoice and balance exactly as issued.
    """
    # No silent fallback: an unreadable rental_tax table must surface
    # as a read error, not as "nothing pinned" taxed at today's rate.
    rows = store.fetch_all("SELECT rental_id, tax_percent FROM rental_tax")
    return {int(row["rental_id"]): int(row["tax_percent"]) for row in rows}


def _return_day(ends_at: object, tz_name: str = "") -> str:
    """The inclusive return day for a stored exclusive ``ends_at``.

    Bookings store ``ends_at`` at the start of the day after the return
    day (the asset is blocked through the whole return day), while the
    move form asks for the return day itself, as the bookings import
    does. Prefilling the stored date would silently add a day when the
    form is submitted unchanged, so step back one day. The day is the
    shop-time day: the stored UTC date can be the day before.
    """
    text = _shop_day(ends_at, tz_name)
    try:
        return (date.fromisoformat(text) - timedelta(days=1)).isoformat()
    except ValueError:
        return text


def _booking_window_text(starts_at: object, ends_at: object, tz_name: str) -> str:
    """A booking window as the customer was told it.

    Day bookings (the create form and the bookings import) store a
    half-open window ending at shop midnight after the return day, so
    showing the stored ``ends_at`` would name a day later than the
    return day in the success message. Show those as the start and
    return days, in the success message's own words. A window with a
    real time of day keeps its instants, labelled shop time.
    """
    zone = _zone(tz_name)
    if zone is not None:
        try:
            start = parse_instant(str(starts_at)).astimezone(zone)
            end = parse_instant(str(ends_at)).astimezone(zone)
        except KitwardError:
            start = end = None
        if (
            start is not None
            and end is not None
            and end > start
            and (start.hour, start.minute, start.second, start.microsecond) == (0, 0, 0, 0)
            and (end.hour, end.minute, end.second, end.microsecond) == (0, 0, 0, 0)
        ):
            return (
                f"{start.date().isoformat()} to "
                f"{(end.date() - timedelta(days=1)).isoformat()} "
                f"shop time, {tz_name}"
            )
    return f"{shop_time_text(starts_at, tz_name)} to {shop_time_text(ends_at, tz_name)}"


def _reservation_actions(
    store: Store,
    row: dict[str, Any],
    *,
    token: str,
    currency: str,
    tz_name: str,
    tax_percent: int | None,
    terms_days: int | None,
    balance_cents: int,
    paid_cents: int,
    deposit_remaining: int,
) -> str:
    shop_time = f"shop time, {tz_name}" if tz_name else "shop time"
    reservation_id, rental_id = int(row["id"]), row["rental_id"]
    base = f"/reservations/{reservation_id}"
    ids = _hidden("reservation_id", reservation_id) + _hidden("customer_id", row["customer_id"])
    if rental_id is not None:
        ids += _hidden("rental_id", rental_id)
    parts: list[str] = []
    if row["status"] == "confirmed" and rental_id is None:
        # Prefill only what the counter still owes: instalments paid
        # on account already cover their share, so a plan paid in
        # full suggests 0 here instead of doubling the held deposit.
        position = checkout_deposit_position(store, reservation_id)
        counter_due = int(position["counter_due_cents"])
        paid_note = (
            f" {_money(int(position['paid_on_account_cents']), currency)} was "
            "already paid on account towards it."
            if int(position["paid_on_account_cents"])
            else ""
        )
        parts.append(
            _form(f"{base}/checkout", token)
            + ids
            + "<h4>Check out</h4>"
            + '<p class="hint">Prefilled with the '
            + f"{_money(counter_due, currency)} still due at the counter "
            f"of the {_money(int(position['agreed_cents']), currency)} "
            f"agreed deposit.{paid_note} Holding a "
            "different amount — less or more — is refused unless "
            "the box below is ticked, so a dropped digit cannot "
            "quietly leave the shop under-secured and an extra "
            "digit cannot record money the shop never took.</p>"
            + _money_input("deposit_held", "Deposit held at the counter", format_money(counter_due))
            + '<label><input type="checkbox" name="deposit_differs_ok" '
            'value="true"> Deposit held differs from the booking '
            "deposit — record the difference anyway</label>"
            + _input("pickup_name", "Collected by (authorized pickup name, if registered)")
            + _input("at", f"Checked out at ({shop_time})", required=True, kind="datetime-local")
            + '<button type="submit">Check out</button></form>'
        )
        parts.append(
            _form(f"{base}/modify", token)
            + ids
            + "<h4>Move the booking</h4>"
            + _input(
                "starts_on",
                "New start day",
                _shop_day(row["starts_at"], tz_name),
                required=True,
                kind="date",
            )
            + _input(
                "ends_on",
                "New return day",
                _return_day(row["ends_at"], tz_name),
                required=True,
                kind="date",
            )
            + '<button type="submit">Move booking</button></form>'
        )
        parts.append(
            _form(f"{base}/cancel", token)
            + ids
            + '<button type="submit">Cancel booking</button></form>'
        )
    if rental_id is not None and row["rental_status"] == "out":
        parts.append(
            _form(f"{base}/return", token)
            + ids
            + "<h4>Take the return</h4>"
            + _input("at", f"Returned at ({shop_time})", required=True, kind="datetime-local")
            + _money_input("damage", "Damage charge", "0.00")
            + _money_input("cleaning", "Cleaning charge", "0.00")
            + '<button type="submit">Record return</button></form>'
        )
    due_cents = balance_cents
    if rental_id is not None:
        if tax_percent is not None and terms_days is not None:
            try:
                invoice = build_invoice(
                    store, int(rental_id), tax_percent=tax_percent, payment_terms_days=terms_days
                )
            except (KitwardError, ValueError, OverflowError) as error:
                # An unreadable invoice is shown as an error, never
                # silently dropped: without it the amount due would
                # fall back to the tax-excluded ledger balance, so
                # the payment form is withheld until it can be read.
                invoice = None
                due_cents = 0
                detail = error.message if isinstance(error, KitwardError) else str(error)
                parts.append(
                    '<p class="error" role="alert">The invoice for this '
                    f"booking could not be read: {_esc(detail)}. No payment "
                    "is taken against an unreadable invoice.</p>"
                )
            if invoice is not None:
                # The customer pays the invoice total, tax included, so
                # the amount still due on screen is the invoice balance
                # due, not the tax-excluded ledger balance. Paying only
                # the ledger balance would leave the tax uncollectable.
                due_cents = int(invoice["balance_due_cents"])
                parts.append(
                    f'<p>Invoice <a href="{base}/invoice">'
                    f"{_esc(invoice['invoice_number'])}</a>: subtotal "
                    f"{_money(int(invoice['subtotal_cents']), currency)}, tax "
                    f"{_esc(tax_percent)}% = {_money(int(invoice['tax_cents']), currency)} "
                    "(tax shown on the invoice separately), "
                    f"total {_money(int(invoice['total_cents']), currency)}, paid "
                    f"{_money(int(invoice['payments_applied_cents']), currency)}, "
                    "balance due including tax "
                    f"{_money(int(invoice['balance_due_cents']), currency)}. "
                    f"Payment terms: {_esc(terms_days)} days "
                    f"(due {_esc(shop_time_text(invoice['due_date'], tz_name))}).</p>"
                )
        else:
            parts.append(
                "<p>No invoice yet: finish the shop setup in step 1 so "
                "the tax percent and payment terms on the invoice are "
                "the shop's own, not assumed.</p>"
            )
    if rental_id is not None and due_cents > 0:
        parts.append(
            _form(f"{base}/pay", token)
            + ids
            + "<h4>Take a payment</h4>"
            + '<p class="hint">Prefilled with the balance due '
            "including tax; a smaller part payment is fine, and "
            "this form stays until the balance due is zero.</p>"
            + _money_input("amount", "Amount (balance due including tax)", format_money(due_cents))
            + _input("method", "Method (e.g. cash, card)")
            + '<button type="submit">Record payment</button></form>'
        )
    if rental_id is not None and paid_cents > 0:
        parts.append(
            _form(f"{base}/correct-payment", token)
            + ids
            + "<h4>Correct a payment</h4>"
            + '<p class="hint">Recorded as paid on this booking: '
            + f"{_money(paid_cents, currency)}. If a payment was "
            "entered by mistake, hand back part or all of it here; "
            "the balance due goes back up by the same amount, and "
            "deposit kept against the balance returns to "
            "refundable first.</p>"
            + _money_input("amount", "Amount to correct")
            + _input("method", "Method (e.g. cash, card)")
            + '<button type="submit">Correct payment</button></form>'
        )
    if rental_id is not None and row["rental_status"] == "returned" and deposit_remaining > 0:
        parts.append(
            _form(f"{base}/refund-deposit", token)
            + ids
            + "<h4>Refund the deposit</h4>"
            + _money_input("amount", "Amount", format_money(deposit_remaining))
            + _input("method", "Method (e.g. cash, card)")
            + '<button type="submit">Refund deposit</button></form>'
        )
    return "".join(parts)


def _reservations_section(
    store: Store,
    *,
    token: str,
    currency: str,
    tz_name: str,
    tax_percent: int | None,
    terms_days: int | None,
    maps: dict[str, dict[int, int]],
) -> str:
    rows = store.fetch_all(
        "SELECT r.id, r.customer_id, r.starts_at, r.ends_at, r.status, "
        "r.quoted_cents, r.deposit_cents, r.note, c.code AS customer_code, "
        "c.name AS customer_name, rt.id AS rental_id, rt.status AS rental_status, "
        "rt.checked_out_at, rt.due_at, rt.returned_at, rt.deposit_held_cents "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id ORDER BY r.starts_at, r.id"
    )
    assets: dict[int, list[str]] = {}
    for line in store.fetch_all(
        "SELECT l.reservation_id AS reservation_id, a.code AS code, a.name AS name "
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id ORDER BY a.code"
    ):
        assets.setdefault(int(line["reservation_id"]), []).append(
            f"{line['code']} ({line['name']})"
        )
    frozen = _frozen_tax(store)
    parts = ["<section><h2>5. Reservations</h2>"]
    if not rows:
        parts.append(
            "<p>No reservations yet. Create a booking in step 4, "
            "or import bookings in step 3, and they will appear "
            "here.</p>"
        )
    for row in rows:
        reservation_id, rental_id = int(row["id"]), row["rental_id"]
        head = (
            f"<article><h3>Reservation {reservation_id} — "
            f"{_esc(row['customer_code'])} ({_esc(row['customer_name'])})</h3>"
            f"<p>Status: {_esc(row['status'])}; "
            f"{_esc(_booking_window_text(row['starts_at'], row['ends_at'], tz_name))}; quoted "
            f"{_money(int(row['quoted_cents']), currency)}; deposit "
            f"{_money(int(row['deposit_cents']), currency)}.</p>"
        )
        if assets.get(reservation_id):
            head += f"<p>Assets: {_esc(', '.join(assets[reservation_id]))}</p>"
        if row["note"]:
            head += f"<p>Note: {_esc(row['note'])}</p>"
        balance_cents = paid_cents = deposit_remaining = 0
        # This rental's invoice keeps the rate it was issued at; only
        # a rental never pinned follows the shop's current rate.
        rental_tax = tax_percent
        if rental_id is not None and int(rental_id) in frozen:
            rental_tax = frozen[int(rental_id)]
        if rental_id is not None:
            charges = maps["charges_rental"].get(int(rental_id), 0)
            paid = paid_cents = maps["paid_rental"].get(int(rental_id), 0)
            balance_cents = charges - paid
            due_cents = balance_cents + _tax_cents(charges, rental_tax)
            held = int(row["deposit_held_cents"] or 0)
            balance = deposit_balance(store, int(rental_id))
            cash_refunded = int(balance["cash_refunded_cents"])
            applied = int(balance["applied_cents"])
            deposit_remaining = int(balance["remaining_cents"])
            booking_deposit = int(row["deposit_cents"])
            if held < booking_deposit:
                deposit_note = (
                    f" <strong>Deposit shortfall: held {_money(held, currency)} "
                    f"is {_money(booking_deposit - held, currency)} short of "
                    f"the {_money(booking_deposit, currency)} booking deposit "
                    "— chase the difference.</strong>"
                )
            elif held > booking_deposit:
                deposit_note = (
                    f" Held is {_money(held - booking_deposit, currency)} more "
                    f"than the {_money(booking_deposit, currency)} booking "
                    "deposit."
                )
            else:
                deposit_note = ""
            head += (
                f"<p>Rental {int(rental_id)}: {_esc(row['rental_status'])}; "
                f"out {_esc(shop_time_text(row['checked_out_at'], tz_name))}, "
                f"due {_esc(shop_time_text(row['due_at'], tz_name))}"
                + (
                    f", returned {_esc(shop_time_text(row['returned_at'], tz_name))}"
                    if row["returned_at"]
                    else ""
                )
                + f". Charges {_money(charges, currency)}, paid "
                f"{_money(paid, currency)}, "
                + (
                    f"balance due including tax {_money(due_cents, currency)}"
                    if rental_tax is not None
                    else f"balance {_money(balance_cents, currency)}"
                )
                + f". Deposit held {_money(held, currency)}, refunded "
                f"{_money(cash_refunded, currency)}"
                + (f", applied to balance {_money(applied, currency)}" if applied else "")
                + f", remaining "
                f"{_money(deposit_remaining, currency)}.{deposit_note}</p>"
            )
        parts.append(head)
        parts.append(
            _reservation_actions(
                store,
                row,
                token=token,
                currency=currency,
                tz_name=tz_name,
                tax_percent=rental_tax,
                terms_days=terms_days,
                balance_cents=balance_cents,
                paid_cents=paid_cents,
                deposit_remaining=deposit_remaining,
            )
        )
        parts.append("</article>")
    parts.append("</section>")
    return "".join(parts)


def _customer_forms(
    customers: list[dict[str, Any]],
    *,
    token: str,
    currency: str,
    tz_name: str,
    customer_values: Mapping[str, str] | None,
) -> str:
    """Edit and block/unblock forms for each existing customer.

    The code is the account's permanent name and is not editable here;
    name, contact and credit limit are, and blocking is its own button
    so saving an edit can never silently unblock anybody. A refused
    edit comes back with its typed values in place.
    """
    typed = customer_values or {}
    parts = ["<h3>Customers</h3>"]
    for customer in customers:
        code = str(customer["code"])
        mine = typed if typed.get("customer_code") == code else {}
        blocked = bool(customer["blocked"])
        state = "blocked" if blocked else "active"
        parts.append(
            f"<article><h4>{_esc(code)} ({_esc(customer['name'])}) — {state}</h4>"
            f"<p>Registered {_esc(shop_time_text(customer['created_at'], tz_name))}; "
            f"credit limit {_money(int(customer['credit_limit_cents']), currency)}.</p>"
        )
        parts.append(
            _form(f"/customers/{code}/edit", token)
            + _input("name", "Customer name", mine.get("name", customer["name"]), required=True)
            + _input("contact", "Contact", mine.get("contact", customer["contact"]))
            + _money_input(
                "credit_limit",
                "Credit limit",
                mine.get("credit_limit", format_money(int(customer["credit_limit_cents"]))),
            )
            + '<button type="submit">Save customer</button></form>'
        )
        action, label = ("unblock", "Unblock customer") if blocked else ("block", "Block customer")
        hint = (
            "Blocking stops new bookings and checkouts; history, "
            "balances and deposits are untouched."
            if not blocked
            else "Unblocking allows new bookings and checkouts again."
        )
        parts.append(
            _form(f"/customers/{code}/{action}", token)
            + f'<p class="hint">{hint}</p>'
            + f'<button type="submit">{label}</button></form>'
        )
        parts.append("</article>")
    return "".join(parts)


def _balances_section(
    store: Store,
    *,
    token: str,
    currency: str,
    tz_name: str,
    tax_percent: int | None,
    maps: dict[str, dict[int, int]],
    customer_values: Mapping[str, str] | None = None,
) -> str:
    try:
        customers = store.fetch_all(
            "SELECT id, code, name, contact, credit_limit_cents, blocked, created_at "
            "FROM customers ORDER BY code"
        )
        for customer in customers:
            # A corrupt row is a read error, never an empty list.
            int(customer["credit_limit_cents"])
            int(customer["blocked"])
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise EnvironmentError_(
            f"customers could not be read ({exc}); this is not an empty shop",
            code="customer_read_failed",
        ) from exc
    # Tax is charged per rental invoice, so sum it rental by rental;
    # the balance owed is what the customer still has to hand over,
    # tax included, matching each invoice's balance due.
    tax_customer: dict[int, int] = {}
    if tax_percent is not None:
        frozen = _frozen_tax(store)
        for row in store.fetch_all(
            "SELECT r.customer_id AS customer_id, rt.id AS rental_id "
            "FROM rentals rt JOIN reservations r ON r.id = rt.reservation_id"
        ):
            # Each rental at the rate its invoice was issued at, so a
            # shop rate change cannot move a settled balance.
            _add(
                tax_customer,
                int(row["customer_id"]),
                _tax_cents(
                    maps["charges_rental"].get(int(row["rental_id"]), 0),
                    frozen.get(int(row["rental_id"]), tax_percent),
                ),
            )
    parts = ["<section><h2>6. Balances, backup and restore</h2>"]
    if customers:
        rows = ""
        for customer in customers:
            customer_id = int(customer["id"])
            charges = maps["charges_customer"].get(customer_id, 0)
            tax = tax_customer.get(customer_id, 0)
            paid = maps["paid_customer"].get(customer_id, 0)
            deposit_left = (
                maps["held_customer"].get(customer_id, 0)
                - maps["refunded_customer"].get(customer_id, 0)
                - maps["deposit_adjustment_customer"].get(customer_id, 0)
            )
            rows += (
                f"<tr><td>{_esc(customer['code'])} ({_esc(customer['name'])})</td>"
                f"<td>{_money(charges, currency)}</td>"
                + (f"<td>{_money(tax, currency)}</td>" if tax_percent is not None else "")
                + f"<td>{_money(paid, currency)}</td>"
                f"<td>{_money(charges + tax - paid, currency)}</td>"
                f"<td>{_money(deposit_left, currency)}</td></tr>"
            )
        parts.append(
            "<table><tr><th>Customer</th><th>Charges</th>"
            + ("<th>Tax</th>" if tax_percent is not None else "")
            + "<th>Paid</th><th>Balance owed"
            + (" incl. tax" if tax_percent is not None else "")
            + "</th><th>Deposit still held</th></tr>"
            f"{rows}</table>"
            '<p class="hint">Tax is at the rate each invoice was '
            "issued at. Deposits held are the customer's money in "
            "custody; they do not reduce the balance owed.</p>"
        )
        parts.append(
            _customer_forms(
                customers,
                token=token,
                currency=currency,
                tz_name=tz_name,
                customer_values=customer_values,
            )
        )
    else:
        parts.append("<p>No customers yet; import them in step 3.</p>")
    parts.append(
        _form("/backup", token)
        + "<h3>Back up the database</h3>"
        + _input("destination", "Backup file path", required=True)
        + '<button type="submit">Back up</button></form>'
    )
    parts.append(
        _form("/restore", token)
        + "<h3>Restore a backup</h3>"
        + _input("source", "Backup file to restore from", required=True)
        + _input("destination", "Restore to file path", required=True)
        + '<label><input type="checkbox" name="overwrite" value="true"> '
        "Overwrite the destination if it already exists</label>"
        + '<button type="submit">Restore</button></form>'
    )
    parts.append("</section>")
    return "".join(parts)


def render_day(
    store: Store,
    *,
    token: str,
    message: str = "",
    error: str = "",
    preview: Any = None,
    asset_values: Mapping[str, str] | None = None,
    booking_values: Mapping[str, str] | None = None,
    customer_values: Mapping[str, str] | None = None,
) -> str:
    """Render the whole rental day as one HTML page.

    ``preview`` is the import preview the web layer staged (kind, first
    lines, result counts and row errors, and whether it can be applied);
    when it is absent the import forms simply wait for a file.
    """
    settings = _settings(store)
    values = settings or {}
    currency = str(values.get("currency", "")).strip()
    tz_name = str(values.get("timezone", "")).strip()
    tax_percent = _whole(values.get("tax_percent"), low=0, high=100)
    terms_days = _whole(values.get("terms_days"), low=0, high=365)
    shop_name = str(values.get("name", "")).strip()
    title = f"{shop_name} — rental day" if shop_name else "Kitward rental day"
    maps = _ledger_maps(store)
    parts = [
        "<!DOCTYPE html>",
        '<html lang="en"><head><meta charset="utf-8">',
        f"<title>{_esc(title)}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{_esc(title)}</h1>",
    ]
    if message:
        parts.append(f'<p class="message" role="status">{_esc(message)}</p>')
    if error:
        parts.append(f'<p class="error" role="alert">{_esc(error)}</p>')
    parts.append(_setup_section(settings, token))
    parts.append(_registry_section(store, token, currency, asset_values))
    parts.append(
        "<section><h2>3. Customers and bookings: add or import</h2>"
        + _customer_form(token, currency, tz_name, customer_values)
        + _customer_list(store, currency, tz_name)
        + "<p>Preview first: nothing is imported until you apply a preview, "
        "and rows with problems are listed by row.</p>"
        + _import_form("customers", "Import customers", "code, name, contact, credit_limit", token)
        + _import_form(
            "bookings", "Import bookings", "customer_code, asset_code, starts_on, ends_on", token
        )
        + (_preview_block(preview, token) if preview is not None else "")
        + "</section>"
    )
    parts.append(
        _booking_section(
            store, token=token, currency=currency, tz_name=tz_name, values=booking_values
        )
    )
    parts.append(
        _reservations_section(
            store,
            token=token,
            currency=currency,
            tz_name=tz_name,
            tax_percent=tax_percent,
            terms_days=terms_days,
            maps=maps,
        )
    )
    parts.append(
        _balances_section(
            store,
            token=token,
            currency=currency,
            tz_name=tz_name,
            tax_percent=tax_percent,
            maps=maps,
            customer_values=customer_values,
        )
    )
    parts.append("</body></html>")
    return "".join(parts)
