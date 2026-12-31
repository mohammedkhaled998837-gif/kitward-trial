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
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.deposit_balance import checkout_deposit_position, deposit_balance
from kitward.errors import EnvironmentError_, KitwardError
from kitward.invoices import build_invoice
from kitward.ledger import deposit_applied_positions
from kitward.ledger_rows import rental_tax as _rental_tax
from kitward.money import format_money
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.turnaround import list_turnaround

__all__ = ["read_or_refuse", "render_day", "shop_time_text"]

_Read = TypeVar("_Read")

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
    return (
        f'<label>{_esc(label)} <input type="{kind}" name="{_esc(name)}" '
        f'value="{_esc(value)}"{_when(required, " required")}{extra}></label>'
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


def _currency_hint(currency: str) -> str:
    """The currency beside a money label, once the shop has set one."""
    return f" in {_esc(currency)}" if currency else ""


def _shop_time_label(tz_name: str) -> str:
    return f"shop time, {tz_name}" if tz_name else "shop time"


def _hint(text: str) -> str:
    return f'<p class="hint">{text}</p>'


def _checkbox(name: str, label: str, *, checked: bool = False) -> str:
    mark = _when(checked, " checked")
    return f'<label><input type="checkbox" name="{_esc(name)}" value="true"{mark}> {label}</label>'


def _select(name: str, label: str, options: str, *, required: bool = True) -> str:
    req = _when(required, " required")
    return f'<label>{_esc(label)} <select name="{_esc(name)}"{req}>{options}</select></label>'


def _number_input(name: str, label: str, value: object, *, low: int, high: int) -> str:
    return _input(
        name,
        label,
        value,
        required=True,
        kind="number",
        extra=f' min="{low}" max="{high}" step="1"',
    )


def _day_inputs(start_label: str, start_value: object, end_label: str, end_value: object) -> str:
    """The start and return day fields every booking form asks for."""
    fields = (("starts_on", start_label, start_value), ("ends_on", end_label, end_value))
    return "".join(
        _input(name, label, value, required=True, kind="date") for name, label, value in fields
    )


def _moment_input(label: str) -> str:
    """When a checkout or a return happened, in shop time."""
    return _input("at", label, required=True, kind="datetime-local")


def _section(title: str, *chunks: str) -> str:
    return f"<section><h2>{title}</h2>" + "".join(chunks) + "</section>"


def _when(condition: bool, chunk: str) -> str:
    return chunk if condition else ""


def _listed(label: str, rows: list[dict[str, Any]]) -> str:
    """A register named on one line, or nothing when it is empty."""
    if not rows:
        return ""
    listed = ", ".join(f"{row['code']} ({row['name']})" for row in rows)
    return f"<p>{label}: {_esc(listed)}</p>"


def _missing_note(pairs: tuple[tuple[str, list[dict[str, Any]]], ...], form_name: str) -> str:
    """What must exist before a form appears, or "" when all of it does."""
    missing = [label for label, rows in pairs if not rows]
    if not missing:
        return ""
    return (
        f"<p>Add {' and '.join(missing)} first; the {form_name} form appears once both exist.</p>"
    )


_CUSTOMER_QUERIES = {
    "list": "SELECT code, name, contact, credit_limit_cents, blocked, created_at "
    "FROM customers ORDER BY code",
    "booking": "SELECT code, name, blocked FROM customers ORDER BY code",
    "balances": "SELECT id, code, name, contact, credit_limit_cents, blocked, created_at "
    "FROM customers ORDER BY code",
}


def _customer_rows(store: Store, screen: str) -> list[dict[str, Any]]:
    """Every customer in code order, with the columns a screen reads."""
    return store.fetch_all(_CUSTOMER_QUERIES[screen])


def read_or_refuse(
    read: Callable[[], _Read],
    message: str,
    code: str,
    *,
    error: type[KitwardError] = EnvironmentError_,
    failures: tuple[type[Exception], ...] = (sqlite3.Error,),
) -> _Read:
    """A register that cannot be read is an error, never an empty shop.

    Every screen read of the customer register — the list, the
    balances, the booking form, and the customer edit/block write in
    the web layer — refuses the same way when the database cannot be
    read: the named error with its own message (``{error}`` in it is
    the database failure), never an empty list or a silent no-op
    that poses as a shop with nobody in it.
    """
    try:
        return read()
    except failures as exc:
        raise error(message.replace("{error}", str(exc)), code=code) from exc


@dataclass(frozen=True)
class _Day:
    """Everything every section of the page reads, gathered once.

    The store, the form token, the shop's currency and timezone, its
    tax percent and payment terms, and the ledger maps: each section
    used to take the same handful of these as its own parameters.
    """

    store: Store
    token: str
    currency: str = ""
    tz_name: str = ""
    tax_percent: int | None = None
    terms_days: int | None = None
    maps: dict[str, dict[int, int]] = field(default_factory=dict)

    def money(self, cents: int) -> str:
        """An amount in the shop's currency, as every screen shows it."""
        return _money(cents, self.currency)

    def money_hint(self) -> str:
        return _currency_hint(self.currency)

    @property
    def time_label(self) -> str:
        return _shop_time_label(self.tz_name)

    def shop_time(self, value: object) -> str:
        return shop_time_text(value, self.tz_name)

    def form_block(
        self,
        action: str,
        button: str,
        *fields: str,
        heading: str = "",
        level: int = 3,
        hidden: str = "",
        multipart: bool = False,
    ) -> str:
        """One screen form: token, hidden ids, heading, fields, button.

        Every form on the page has this shape; only the fields, the
        heading and the button words differ between screens.
        """
        title = f"<h{level}>{heading}</h{level}>" if heading else ""
        return (
            _form(action, self.token, multipart=multipart)
            + hidden
            + title
            + "".join(fields)
            + f'<button type="submit">{button}</button></form>'
        )

    def money_method_form(
        self,
        action: str,
        hidden: str,
        heading: str,
        amount_label: str,
        amount_value: object,
        button: str,
        *,
        hint: str = "",
    ) -> str:
        """A money amount and the method it moved by: pay, correct, refund."""
        fields = [_hint(hint)] if hint else []
        fields.append(_money_input("amount", amount_label, amount_value))
        fields.append(_input("method", "Method (e.g. cash, card)"))
        return self.form_block(action, button, *fields, heading=heading, level=4, hidden=hidden)

    def code_name_form(
        self,
        action: str,
        heading: str,
        code_label: str,
        name_label: str,
        button: str,
        *extra_fields: str,
    ) -> str:
        """Add one register entry named by its code: a depot, a category."""
        return self.form_block(
            action,
            button,
            _input("code", code_label, required=True),
            _input("name", name_label, required=True),
            *extra_fields,
            heading=heading,
        )


def _zone(tz_name: str) -> ZoneInfo | None:
    """The shop's zone, or None when setup has not named a real one."""
    if not tz_name:
        return None
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def _in_zone(text: str, tz_name: str) -> tuple[ZoneInfo | None, datetime | None]:
    """The shop zone and a stored instant in it, either unreadable as None.

    The zone is None when setup has not named a real one; the moment
    is None when there is no zone or the stored text is not an
    instant. Callers word those two failures differently, so both
    come back instead of one error for the pair.
    """
    zone = _zone(tz_name)
    if zone is None:
        return None, None
    try:
        return zone, parse_instant(text).astimezone(zone)
    except KitwardError:
        return zone, None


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
    zone, moment = _in_zone(text, tz_name)
    if zone is None:
        return f"{text} (stored UTC; shop timezone not set or unreadable)"
    if moment is None:
        return f"unreadable stored time: {text}"
    shown = moment.strftime("%Y-%m-%d %H:%M")
    if moment.second:
        shown += moment.strftime(":%S")
    return f"{shown} {tz_name}"


def _shop_day(value: object, tz_name: str) -> str:
    """The shop-time calendar day of a stored instant, for form fields."""
    text = str(value)
    _, moment = _in_zone(text, tz_name)
    return moment.date().isoformat() if moment is not None else text[:10]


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
        from kitward.webui import shop_settings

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


def _setup_section(settings: dict[str, Any] | None, day: _Day) -> str:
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
            "relabelled at the same amounts. Timezone cannot change "
            "once live bookings or recorded payments exist, so "
            "recorded money never moves across a month boundary.</p>"
        )
    else:
        intro = (
            "<p>The shop is not set up yet. Fill in every field; nothing is assumed for you.</p>"
        )
    text_fields = (
        ("name", "Shop name"),
        ("timezone", "Timezone (IANA name, e.g. Africa/Cairo)"),
        ("currency", "Currency (ISO code, e.g. EGP)"),
    )
    number_fields = (
        ("tax_percent", "Tax percent", 100),
        ("terms_days", "Payment terms (days)", 365),
    )
    fields = [
        _input(name, label, values.get(name, ""), required=True) for name, label in text_fields
    ]
    fields += [
        _number_input(name, label, values.get(name, ""), low=0, high=high)
        for name, label, high in number_fields
    ]
    return _section("1. Shop setup", intro, day.form_block("/setup", "Save shop setup", *fields))


def _options(rows: list[dict[str, Any]], selected: str = "", *, mark_blocked: bool = False) -> str:
    return "".join(
        f'<option value="{_esc(row["code"])}"'
        f"{' selected' if str(row['code']) == selected else ''}>"
        f"{_esc(row['code'])} — {_esc(row['name'])}"
        f"{' (blocked)' if mark_blocked and row['blocked'] else ''}</option>"
        for row in rows
    )


def _registry_section(day: _Day, asset_values: Mapping[str, str] | None = None) -> str:
    # A refused asset submission comes back with what was typed, so the
    # clerk corrects the one wrong field instead of retyping the form.
    typed = asset_values or {}
    depots = day.store.fetch_all(
        "SELECT code, name, address FROM depots WHERE active = 1 ORDER BY code"
    )
    categories = day.store.fetch_all("SELECT code, name FROM categories ORDER BY code")
    money_fields = (
        ("daily_rate", "Daily rate"),
        ("deposit", "Deposit"),
        ("replacement", "Replacement value"),
    )
    asset_form = day.form_block(
        "/asset",
        "Add asset",
        _input("code", "Asset code", typed.get("code", ""), required=True),
        _input("name", "Asset name", typed.get("name", ""), required=True),
        _select("category_code", "Category", _options(categories, typed.get("category_code", ""))),
        _select("depot_code", "Depot", _options(depots, typed.get("depot_code", ""))),
        _input("serial", "Serial (optional)", typed.get("serial", "")),
        *(
            _money_input(name, f"{label}{day.money_hint()}", typed.get(name, ""))
            for name, label in money_fields
        ),
        heading="Add an asset",
    )
    return _section(
        "2. Depot, category and asset",
        day.code_name_form(
            "/depot",
            "Add a depot",
            "Depot code",
            "Depot name",
            "Add depot",
            _input("address", "Address"),
        ),
        day.code_name_form(
            "/category", "Add a category", "Category code", "Category name", "Add category"
        ),
        _listed("Depots", depots),
        _listed("Categories", categories),
        asset_form
        if depots and categories
        else _missing_note((("a depot", depots), ("a category", categories)), "asset"),
    )


def _customer_form(day: _Day, values: Mapping[str, str] | None = None) -> str:
    typed = values or {}
    return day.form_block(
        "/customer",
        "Add customer",
        _input("code", "Customer code", typed.get("code", ""), required=True),
        _input("name", "Customer name", typed.get("name", ""), required=True),
        _input("contact", "Contact (optional)", typed.get("contact", "")),
        _money_input(
            "credit_limit",
            f"Credit limit{day.money_hint()} (blank or 75 means 75.00; 0 means no credit)",
            typed.get("credit_limit", ""),
            required=False,
        ),
        _checkbox(
            "blocked",
            "Blocked (cannot book or check out)",
            checked=typed.get("blocked") == "true",
        ),
        _hint(
            "Added customers are listed with the shop "
            f"time they were created ({_esc(day.tz_name) if day.tz_name else 'shop timezone'})."
        ),
        heading="Add a customer",
    )


def _customer_list(day: _Day) -> str:
    rows = read_or_refuse(
        lambda: _customer_rows(day.store, "list"),
        "customers could not be read from the database; this is a read error, not an empty shop",
        "customer_read_failed",
        error=KitwardError,
    )
    if not rows:
        return "<p>No customers yet.</p>"
    items = []
    for row in rows:
        limit = int(row["credit_limit_cents"])
        credit = day.money(limit) if limit else "no credit"
        blocked = ", blocked" if row["blocked"] else ""
        contact = f", {_esc(row['contact'])}" if row["contact"] else ""
        items.append(
            f"<li>{_esc(row['code'])} — {_esc(row['name'])}{contact}, "
            f"credit limit {credit}{blocked}, added "
            f"{_esc(day.shop_time(row['created_at']))}</li>"
        )
    return "<p>Customers:</p><ul>" + "".join(items) + "</ul>"


def _import_form(day: _Day, kind: str, title: str, columns: str) -> str:
    return day.form_block(
        f"/import/{kind}/preview",
        "Preview import",
        _hint(f"CSV columns: {_esc(columns)}"),
        '<label>CSV file <input type="file" name="file" accept=".csv,text/csv" required></label>',
        _select(
            "encoding",
            "File encoding",
            '<option value="utf-8">UTF-8</option>'
            '<option value="windows-1256">Windows-1256 (Arabic)</option>',
        ),
        _when(
            kind == "bookings",
            _input(
                "date_format", "Date format in the file (e.g. %Y-%m-%d or %d/%m/%Y)", required=True
            ),
        ),
        heading=_esc(title),
        multipart=True,
    )


def _preview_block(day: _Day, preview: Any) -> str:
    kind = str(_get(preview, "kind", "table", default="")).strip().lower()
    kind = {"customer": "customers", "booking": "bookings"}.get(kind, kind)
    filename = _get(preview, "filename", "file_name")
    lines = _get(preview, "first_lines", "lines", "head", "preview_lines", "sample")
    if isinstance(lines, str):
        lines = lines.splitlines()
    shown = "\n".join(str(line) for line in list(lines)[:20]) if lines else ""
    result = _get(preview, "result", "counts", "summary", default={}) or {}
    counts = [
        (key, _get(result, key, default=_get(preview, key)))
        for key in ("total", "rows", "valid", "imported", "booked", "created", "skipped", "failed")
    ]
    counts = [(key, value) for key, value in counts if value is not None]
    count_rows = "".join(
        f"<tr><th>{_esc(key)}</th><td>{_esc(value)}</td></tr>" for key, value in counts
    )
    parts = [
        f"<h3>Import preview{': ' + _esc(kind) if kind else ''}</h3>",
        _when(bool(filename), f"<p>File: {_esc(filename)}</p>"),
        _when(bool(lines), f"<p>First lines of the file:</p><pre>{_esc(shown)}</pre>"),
        _when(bool(counts), f"<table>{count_rows}</table>"),
    ]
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
        errors_chunk = (
            "<p>Rows that would not be imported:</p>"
            f"<table><tr><th>Row</th><th>Problem</th></tr>{rows}</table>"
        )
    else:
        errors_chunk = "<p>No row errors.</p>"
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
        apply_chunk = day.form_block(f"/import/{kind}/apply", "Apply this import", hidden=carry)
    else:
        apply_chunk = "<p>Nothing would be applied</p>"
    return "".join([*parts, errors_chunk, apply_chunk])


def _asset_box(day: _Day, row: dict[str, Any], chosen: set[str]) -> str:
    """One asset checkbox on the booking form, priced as quoted."""
    unavailable = str(row["status"]) in ("retired", "lost")
    return (
        f'<label><input type="checkbox" name="asset_codes" '
        f'value="{_esc(row["code"])}"'
        f"{' checked' if str(row['code']) in chosen else ''}"
        f"{' disabled' if unavailable else ''}> "
        f"{_esc(row['code'])} — {_esc(row['name'])} at "
        f"{_esc(row['depot_code'])}: "
        f"{day.money(int(row['daily_rate_cents']))} a day, deposit "
        f"{day.money(int(row['deposit_cents']))}"
        f"{'' if row['status'] == 'available' else ' (' + _esc(row['status']) + ')'}"
        "</label>"
    )


def _booking_section(day: _Day, values: Mapping[str, str] | None = None) -> str:
    """Create and confirm one booking at the counter.

    The form only collects the customer, the assets and the days; the
    web layer hands them to the same reservation service the CLI and
    the bookings import use, so the quote, the deposit snapshot and
    every clash check are the existing ones. A refused booking comes
    back with what was typed, like a refused asset.
    """
    typed = values or {}

    def register() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return _customer_rows(day.store, "booking"), day.store.fetch_all(
            "SELECT a.code, a.name, a.status, a.daily_rate_cents, "
            "a.deposit_cents, d.code AS depot_code FROM assets a "
            "JOIN depots d ON d.id = a.depot_id ORDER BY a.code"
        )

    # A register that cannot be read is not an empty register:
    # showing "no customers yet" here would send the clerk to
    # re-import people who are already on file.
    customers, assets = read_or_refuse(
        register,
        "the customers and assets could not be read, so the booking "
        "form cannot be shown; this is a database read error, not an "
        "empty shop ({error})",
        "booking_read_failed",
    )
    if not customers or not assets:
        return _section(
            "4. Create a booking",
            _missing_note(
                (
                    ("a customer (import customers in step 3)", customers),
                    ("an asset (add one in step 2)", assets),
                ),
                "booking",
            ),
        )
    chosen = {
        code
        for key in ("asset_codes", "asset_code")
        for code in typed.get(key, "").replace(",", " ").split()
    }
    options = _options(customers, typed.get("customer_code", ""), mark_blocked=True)
    boxes = "".join(_asset_box(day, row, chosen) for row in assets)
    return _section(
        "4. Create a booking",
        day.form_block(
            "/booking",
            "Create and confirm booking",
            _hint(
                f"Days are {day.time_label}. The return day is "
                "included in the booking and the hire is charged for the days "
                "between the two dates, as in the bookings import. The booking "
                "is confirmed straight away: a clash with another booking, "
                "maintenance or a transfer is refused with its reason and "
                "nothing is booked."
            ),
            _select("customer_code", "Customer", options),
            "<fieldset><legend>Assets</legend>" + boxes + "</fieldset>",
            _day_inputs(
                f"Start day ({day.time_label})",
                typed.get("starts_on", ""),
                f"Return day ({day.time_label})",
                typed.get("ends_on", ""),
            ),
            _input("note", "Note (optional)", typed.get("note", "")),
        ),
    )


def _add(totals: dict[int, int], key: int, amount: int) -> None:
    totals[key] = totals.get(key, 0) + amount


def _add_pair(
    maps: dict[str, dict[int, int]],
    base: str,
    customer_id: int,
    rental_id: Any,
    amount: int,
) -> None:
    """One amount into a map pair: the customer's, and its rental's."""
    _add(maps[f"{base}_customer"], customer_id, amount)
    if rental_id is not None:
        _add(maps[f"{base}_rental"], int(rental_id), amount)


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
            "taxable_rental",
            "paid_rental",
            "paid_customer",
            "refunded_rental",
            "refunded_customer",
            "held_customer",
            "applied_rental",
            "deposit_adjustment_rental",
            "deposit_adjustment_customer",
            "tax_rental",
            "tax_customer",
        )
    }
    charge_rows = store.fetch_all(
        "SELECT r.customer_id AS customer_id, ch.rental_id AS rental_id, "
        "ch.amount_cents AS amount_cents, ch.taxable AS taxable FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id"
    )
    for row in charge_rows:
        _add_pair(
            maps, "charges", int(row["customer_id"]), row["rental_id"], int(row["amount_cents"])
        )
        # Taxable-only per rental, as build_invoice sums it: a charge
        # recorded untaxed carries no tax, a legacy row with no flag
        # is taxable; tax itself comes from the one balance rule below.
        if row["taxable"] is None or int(row["taxable"]) == 1:
            _add(maps["taxable_rental"], int(row["rental_id"]), int(row["amount_cents"]))
    # Tax from the one balance rule: each rental at its stored
    # rate, on its taxable lines only, never today's shop rate.
    by_rental: dict[int, list[dict[str, Any]]] = {}
    customer_of: dict[int, int] = {}
    for row in charge_rows:
        by_rental.setdefault(int(row["rental_id"]), []).append(row)
        customer_of[int(row["rental_id"])] = int(row["customer_id"])
    for rental_id, rows in by_rental.items():
        _add_pair(
            maps,
            "tax",
            customer_of[rental_id],
            rental_id,
            int(_rental_tax(store, rental_id, rows)["tax_cents"]),
        )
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
            _add_pair(maps, "refunded", customer_id, rental_id, amount)
            continue
        if row["kind"] == "refund":
            settled = -amount
        elif row["kind"] in ("payment", "writeoff"):
            settled = amount
        else:  # a deposit taken at the counter settles nothing
            continue
        _add_pair(maps, "paid", customer_id, rental_id, settled)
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


def _frozen_terms(store: Store) -> dict[int, int]:
    """Payment terms each rental's invoice was issued under, by rental id."""
    rows = store.fetch_all("SELECT rental_id, terms_days FROM rental_terms")
    return {int(row["rental_id"]): int(row["terms_days"]) for row in rows}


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
    _, start = _in_zone(str(starts_at), tz_name)
    _, end = _in_zone(str(ends_at), tz_name)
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
    day: _Day,
    row: dict[str, Any],
    *,
    tax_percent: int | None,
    terms_days: int | None,
    balance_cents: int,
    paid_cents: int,
    deposit_remaining: int,
) -> str:
    reservation_id, rental_id = int(row["id"]), row["rental_id"]
    base = f"/reservations/{reservation_id}"
    ids = _hidden("reservation_id", reservation_id) + _hidden("customer_id", row["customer_id"])
    if rental_id is not None:
        ids += _hidden("rental_id", rental_id)

    def action(suffix: str, button: str, *fields: str, heading: str = "") -> str:
        """One form on this reservation: its ids, at heading level 4."""
        return day.form_block(
            f"{base}/{suffix}", button, *fields, heading=heading, level=4, hidden=ids
        )

    parts: list[str] = []
    if row["status"] == "confirmed" and rental_id is None:
        # Prefill only what the counter still owes: instalments paid
        # on account already cover their share, so a plan paid in
        # full suggests 0 here instead of doubling the held deposit.
        position = checkout_deposit_position(day.store, reservation_id)
        counter_due = int(position["counter_due_cents"])
        paid_note = (
            f" {day.money(int(position['paid_on_account_cents']))} was "
            "already paid on account towards it."
            if int(position["paid_on_account_cents"])
            else ""
        )
        parts += [
            action(
                "checkout",
                "Check out",
                _hint(
                    "Prefilled with the "
                    f"{day.money(counter_due)} still due at the counter "
                    f"of the {day.money(int(position['agreed_cents']))} "
                    f"agreed deposit.{paid_note} Holding a "
                    "different amount — less or more — is refused unless "
                    "the box below is ticked, so a dropped digit cannot "
                    "quietly leave the shop under-secured and an extra "
                    "digit cannot record money the shop never took."
                ),
                _money_input(
                    "deposit_held", "Deposit held at the counter", format_money(counter_due)
                ),
                _input("deposit_method", "Deposit taken by (cash, card, ...)"),
                _checkbox(
                    "deposit_differs_ok",
                    "Deposit held differs from the booking deposit — record the difference anyway",
                ),
                _input("pickup_name", "Collected by (authorized pickup name, if registered)"),
                _moment_input(f"Checked out at ({day.time_label})"),
                heading="Check out",
            ),
            action(
                "modify",
                "Move booking",
                _day_inputs(
                    "New start day",
                    _shop_day(row["starts_at"], day.tz_name),
                    "New return day",
                    _return_day(row["ends_at"], day.tz_name),
                ),
                heading="Move the booking",
            ),
            action("cancel", "Cancel booking"),
        ]
    if rental_id is not None and row["rental_status"] == "out":
        charges = (("damage", "Damage charge"), ("cleaning", "Cleaning charge"))
        parts.append(
            action(
                "return",
                "Record return",
                _moment_input(f"Returned at ({day.time_label})"),
                *(_money_input(name, label, "0.00") for name, label in charges),
                heading="Take the return",
            )
        )
    due_cents = balance_cents
    if rental_id is not None:
        if tax_percent is not None and terms_days is not None:
            try:
                invoice = build_invoice(
                    day.store,
                    int(rental_id),
                    tax_percent=tax_percent,
                    payment_terms_days=terms_days,
                )
            except (KitwardError, ValueError, OverflowError) as error:
                # An unreadable invoice is shown as an error, never
                # silently dropped: without it the amount due would
                # fall back to the tax-excluded ledger balance, so
                # the payment form is withheld until it can be read.
                invoice = None
                due_cents = 0
                detail = error.message if isinstance(error, KitwardError) else str(error)
                invoice_chunk = (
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
                invoice_chunk = (
                    f'<p>Invoice <a href="{base}/invoice">'
                    f"{_esc(invoice['invoice_number'])}</a>: subtotal "
                    f"{day.money(int(invoice['subtotal_cents']))}, tax "
                    f"{_esc(tax_percent)}% = {day.money(int(invoice['tax_cents']))} "
                    "(tax shown on the invoice separately), "
                    f"total {day.money(int(invoice['total_cents']))}, paid "
                    f"{day.money(int(invoice['payments_applied_cents']))}, "
                    "balance due including tax "
                    f"{day.money(int(invoice['balance_due_cents']))}. "
                    f"Payment terms: {_esc(terms_days)} days "
                    f"(due {_esc(day.shop_time(invoice['due_date']))}).</p>"
                )
            parts.append(invoice_chunk)
        else:
            parts.append(
                "<p>No invoice yet: finish the shop setup in step 1 so "
                "the tax percent and payment terms on the invoice are "
                "the shop's own, not assumed.</p>"
            )
    # Pay, correct and refund are one form shape; each appears only
    # while its amount is still in play on this rental.
    money_forms = (
        (
            due_cents > 0,
            "pay",
            "Take a payment",
            "Amount (balance due including tax)",
            format_money(due_cents),
            "Record payment",
            "Prefilled with the balance due "
            "including tax; a smaller part payment is fine, and "
            "this form stays until the balance due is zero.",
        ),
        (
            paid_cents > 0,
            "correct-payment",
            "Correct a payment",
            "Amount to correct",
            "",
            "Correct payment",
            "Recorded as paid on this booking: "
            f"{day.money(paid_cents)}. If a payment was "
            "entered by mistake, hand back part or all of it here; "
            "the balance due goes back up by the same amount. "
            "Correcting by deposit (or with no method) returns "
            "deposit kept against the balance to refundable; "
            "handing cash or card back keeps it applied.",
        ),
        (
            row["rental_status"] == "returned" and deposit_remaining > 0,
            "refund-deposit",
            "Refund the deposit",
            "Amount",
            format_money(deposit_remaining),
            "Refund deposit",
            "",
        ),
    )
    if rental_id is not None:
        parts += [
            day.money_method_form(f"{base}/{suffix}", ids, heading, label, value, button, hint=hint)
            for shown, suffix, heading, label, value, button, hint in money_forms
            if shown
        ]
    return "".join(parts)


def _reservations_section(day: _Day) -> str:
    rows = day.store.fetch_all(
        "SELECT r.id, r.customer_id, r.starts_at, r.ends_at, r.status, "
        "r.quoted_cents, r.deposit_cents, r.note, c.code AS customer_code, "
        "c.name AS customer_name, rt.id AS rental_id, rt.status AS rental_status, "
        "rt.checked_out_at, rt.due_at, rt.returned_at, rt.deposit_held_cents "
        "FROM reservations r JOIN customers c ON c.id = r.customer_id "
        "LEFT JOIN rentals rt ON rt.reservation_id = r.id ORDER BY r.starts_at, r.id"
    )
    assets: dict[int, list[str]] = {}
    for line in day.store.fetch_all(
        "SELECT l.reservation_id AS reservation_id, a.code AS code, a.name AS name "
        "FROM reservation_lines l JOIN assets a ON a.id = l.asset_id ORDER BY a.code"
    ):
        assets.setdefault(int(line["reservation_id"]), []).append(
            f"{line['code']} ({line['name']})"
        )
    frozen = _frozen_tax(day.store)
    frozen_terms = _frozen_terms(day.store)
    parts: list[str] = []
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
            f"{_esc(_booking_window_text(row['starts_at'], row['ends_at'], day.tz_name))}; quoted "
            f"{day.money(int(row['quoted_cents']))}; deposit "
            f"{day.money(int(row['deposit_cents']))}.</p>"
        )
        if assets.get(reservation_id):
            head += f"<p>Assets: {_esc(', '.join(assets[reservation_id]))}</p>"
        if row["note"]:
            head += f"<p>Note: {_esc(row['note'])}</p>"
        balance_cents = paid_cents = deposit_remaining = 0
        # The balance carries tax at the rental's stored rate
        # only; an unpinned rental is before tax, never taxed at
        # today's shop rate by fallback. Terms are the rental's
        # frozen terms, else the shop's current terms.
        rental_tax = frozen.get(int(rental_id)) if rental_id is not None else None
        rental_terms = day.terms_days
        if rental_id is not None:
            rental_terms = frozen_terms.get(int(rental_id), rental_terms)
            charges = day.maps["charges_rental"].get(int(rental_id), 0)
            paid = paid_cents = day.maps["paid_rental"].get(int(rental_id), 0)
            balance_cents = charges + day.maps["tax_rental"].get(int(rental_id), 0) - paid
            due_cents = balance_cents
            held = int(row["deposit_held_cents"] or 0)
            balance = deposit_balance(day.store, int(rental_id))
            cash_refunded = int(balance["cash_refunded_cents"])
            applied = int(balance["applied_cents"])
            deposit_remaining = int(balance["remaining_cents"])
            # Against the agreed deposit, not the booking snapshot:
            # a negotiated instalment plan total replaces it, so a
            # plan paid in full is no shortfall to chase.
            agreed_deposit = int(
                checkout_deposit_position(day.store, reservation_id)["agreed_cents"]
            )
            deposit_name = (
                "agreed deposit"
                if agreed_deposit != int(row["deposit_cents"])
                else "booking deposit"
            )
            if held < agreed_deposit:
                deposit_note = (
                    f" <strong>Deposit shortfall: held {day.money(held)} "
                    f"is {day.money(agreed_deposit - held)} short of "
                    f"the {day.money(agreed_deposit)} {deposit_name} "
                    "— chase the difference.</strong>"
                )
            elif held > agreed_deposit:
                deposit_note = (
                    f" Held is {day.money(held - agreed_deposit)} more "
                    f"than the {day.money(agreed_deposit)} {deposit_name}."
                )
            else:
                deposit_note = ""
            head += (
                f"<p>Rental {int(rental_id)}: {_esc(row['rental_status'])}; "
                f"out {_esc(day.shop_time(row['checked_out_at']))}, "
                f"due {_esc(day.shop_time(row['due_at']))}"
                + (
                    f", returned {_esc(day.shop_time(row['returned_at']))}"
                    if row["returned_at"]
                    else ""
                )
                + f". Charges {day.money(charges)}, paid "
                f"{day.money(paid)}, "
                + (
                    f"balance due including tax {day.money(due_cents)}"
                    if rental_tax is not None
                    else f"balance {day.money(balance_cents)}"
                )
                + f". Deposit held {day.money(held)}, refunded "
                f"{day.money(cash_refunded)}"
                + (f", applied to balance {day.money(applied)}" if applied else "")
                + f", remaining "
                f"{day.money(deposit_remaining)}.{deposit_note}</p>"
            )
        actions = _reservation_actions(
            day,
            row,
            tax_percent=rental_tax,
            terms_days=rental_terms,
            balance_cents=balance_cents,
            paid_cents=paid_cents,
            deposit_remaining=deposit_remaining,
        )
        parts.append(head + actions + "</article>")
    return _section("5. Reservations", *parts)


def _customer_forms(
    day: _Day,
    customers: list[dict[str, Any]],
    customer_values: Mapping[str, str] | None,
) -> str:
    """Edit and block/unblock forms for each existing customer.

    The code is the account's permanent name and is not editable here;
    name, contact and credit limit are, and blocking is its own button
    so saving an edit can never silently unblock anybody. A refused
    edit comes back with its typed values in place.
    """
    typed = customer_values or {}
    articles = "".join(_customer_article(day, customer, typed) for customer in customers)
    return "<h3>Customers</h3>" + articles


def _customer_article(day: _Day, customer: dict[str, Any], typed: Mapping[str, str]) -> str:
    code = str(customer["code"])
    mine = typed if typed.get("customer_code") == code else {}
    blocked = bool(customer["blocked"])
    state = "blocked" if blocked else "active"
    action, label = ("unblock", "Unblock customer") if blocked else ("block", "Block customer")
    hint = (
        "Blocking stops new bookings and checkouts; history, balances and deposits are untouched."
        if not blocked
        else "Unblocking allows new bookings and checkouts again."
    )
    return (
        f"<article><h4>{_esc(code)} ({_esc(customer['name'])}) — {state}</h4>"
        f"<p>Registered {_esc(day.shop_time(customer['created_at']))}; "
        f"credit limit {day.money(int(customer['credit_limit_cents']))}.</p>"
        + day.form_block(
            f"/customers/{code}/edit",
            "Save customer",
            _input("name", "Customer name", mine.get("name", customer["name"]), required=True),
            _input("contact", "Contact", mine.get("contact", customer["contact"])),
            _money_input(
                "credit_limit",
                "Credit limit",
                mine.get("credit_limit", format_money(int(customer["credit_limit_cents"]))),
            ),
        )
        + day.form_block(f"/customers/{code}/{action}", label, _hint(hint))
        + "</article>"
    )


def _turnaround_section(day: _Day) -> str:
    """Returned assets awaiting cleaning/inspection, with the ready form.

    A return queues the asset and booking/checkout refuse it until a
    named operator marks it ready; without this form a screen-only
    shop could never rent a returned asset again. An unreadable
    queue is a read error on the page, never an empty section.
    """
    try:
        queue = list_turnaround(day.store, timezone_name=day.tz_name or "UTC")
    except KitwardError as error:
        return (
            "<section><h2>Turnaround: returned assets not ready yet</h2>"
            f'<p class="error" role="alert">{_esc(error.message)}</p></section>'
        )
    if not queue:
        return ""
    parts = [
        "<section><h2>Turnaround: returned assets not ready yet</h2>"
        "<p>These assets came back and are awaiting cleaning/inspection; "
        "booking and checkout refuse them until they are marked ready.</p>"
    ]
    for row in queue:
        code = str(row["asset_code"])
        parts.append(
            f"<article><h3>{_esc(code)} ({_esc(row['asset_name'])})</h3>"
            f"<p>In turnaround since {_esc(row['queued_at_local'])} "
            f"at {_esc(row['depot_code'])}.</p>"
            + _form(f"/assets/{code}/ready", day.token)
            + _input(
                "at",
                f"Ready at ({_shop_time_label(day.tz_name)})",
                kind="datetime-local",
            )
            + '<button type="submit">Mark ready for rent</button></form></article>'
        )
    parts.append("</section>")
    return "".join(parts)


def _balances_section(
    day: _Day,
    customer_values: Mapping[str, str] | None = None,
) -> str:
    def checked_customers() -> list[dict[str, Any]]:
        rows = _customer_rows(day.store, "balances")
        for customer in rows:
            # A corrupt row is a read error, never an empty list.
            int(customer["credit_limit_cents"])
            int(customer["blocked"])
        return rows

    customers = read_or_refuse(
        checked_customers,
        "customers could not be read ({error}); this is not an empty shop",
        "customer_read_failed",
        failures=(sqlite3.Error, TypeError, ValueError),
    )
    # Tax is the one balance rule's tax part, per stored rental
    # rate on taxable lines; the balance owed includes it once.
    tax_customer = day.maps["tax_customer"]
    if customers:
        rows = ""
        for customer in customers:
            customer_id = int(customer["id"])
            charges = day.maps["charges_customer"].get(customer_id, 0)
            tax = tax_customer.get(customer_id, 0)
            paid = day.maps["paid_customer"].get(customer_id, 0)
            deposit_left = (
                day.maps["held_customer"].get(customer_id, 0)
                - day.maps["refunded_customer"].get(customer_id, 0)
                - day.maps["deposit_adjustment_customer"].get(customer_id, 0)
            )
            rows += (
                f"<tr><td>{_esc(customer['code'])} ({_esc(customer['name'])})</td>"
                f"<td>{day.money(charges)}</td>"
                + (f"<td>{day.money(tax)}</td>" if day.tax_percent is not None else "")
                + f"<td>{day.money(paid)}</td>"
                f"<td>{day.money(charges + tax - paid)}</td>"
                f"<td>{day.money(deposit_left)}</td></tr>"
            )
        balances = (
            "<table><tr><th>Customer</th><th>Charges</th>"
            + ("<th>Tax</th>" if day.tax_percent is not None else "")
            + "<th>Paid</th><th>Balance owed"
            + (" incl. tax" if day.tax_percent is not None else "")
            + "</th><th>Deposit still held</th></tr>"
            f"{rows}</table>"
            + _hint(
                "Tax is at the rate each invoice was "
                "issued at. Deposits held are the customer's money in "
                "custody; they do not reduce the balance owed."
            )
            + _customer_forms(day, customers, customer_values)
        )
    else:
        balances = "<p>No customers yet; import them in step 3.</p>"
    return _section(
        "6. Balances, backup and restore",
        balances,
        day.form_block(
            "/backup",
            "Back up",
            _input("destination", "Backup file path", required=True),
            heading="Back up the database",
        ),
        day.form_block(
            "/restore",
            "Restore",
            _input("source", "Backup file to restore from", required=True),
            _input("destination", "Restore to file path", required=True),
            _checkbox("overwrite", "Overwrite the destination if it already exists"),
            heading="Restore a backup",
        ),
    )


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
    day = _Day(
        store=store,
        token=token,
        currency=currency,
        tz_name=tz_name,
        tax_percent=tax_percent,
        terms_days=terms_days,
        maps=_ledger_maps(store),
    )
    return "".join(
        [
            "<!DOCTYPE html>",
            '<html lang="en"><head><meta charset="utf-8">',
            f"<title>{_esc(title)}</title><style>{_STYLE}</style></head><body>",
            f"<h1>{_esc(title)}</h1>",
            '<p><a href="/trend">Trend reports</a></p>',
            _when(bool(message), f'<p class="message" role="status">{_esc(message)}</p>'),
            _when(bool(error), f'<p class="error" role="alert">{_esc(error)}</p>'),
            _setup_section(settings, day),
            _registry_section(day, asset_values),
            _section(
                "3. Customers and bookings: add or import",
                _customer_form(day, customer_values),
                _customer_list(day),
                "<p>Preview first: nothing is imported until you apply a preview, "
                "and rows with problems are listed by row.</p>",
                _import_form(
                    day, "customers", "Import customers", "code, name, contact, credit_limit"
                ),
                _import_form(
                    day,
                    "bookings",
                    "Import bookings",
                    "customer_code, asset_code, starts_on, ends_on",
                ),
                _preview_block(day, preview) if preview is not None else "",
            ),
            _booking_section(day, booking_values),
            _reservations_section(day),
            _turnaround_section(day),
            _balances_section(day, customer_values),
            "</body></html>",
        ]
    )
