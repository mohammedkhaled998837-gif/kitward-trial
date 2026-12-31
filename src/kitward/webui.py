"""The counter screen: one local web page over the same services as the CLI.

Every form on the page rendered by :mod:`kitward.webui_pages` posts back
here and is dispatched to the same domain services the command line
calls, so pricing, overlap checks, ledger rules and import row errors
are never reimplemented for the screen. The server binds 127.0.0.1 only,
each form carries a per-process token, and a POST with a foreign Host or
Origin — including this computer on a different port, which is another
program, not this screen — or with fetch metadata that is not
same-origin, or a foreign Referer, even with no Origin at all, is
refused. Shop setup is explicit, in this module's own
``shop_settings`` table: name, timezone, currency, tax percent and
payment terms are all required, none silently defaulted, and trading
refuses until setup exists. CSV imports are preview-then-apply: preview
is a dry run, the decoded text is staged server-side keyed by token and
kind, apply replays it, and a file whose hash is in ``import_files`` is
refused at both steps.
"""

from __future__ import annotations

import hashlib
import html
import re
import secrets
import sqlite3
import threading
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward import (
    backup,
    booking_lifecycle,
    bookings,
    bookings_import,
    customers,
    deposit_balance,
    importing,
    invoices,
    ledger,
    registry,
    registry_places,
    rentals,
    webui_pages,
)
from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    KitwardError,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.money import format_money, parse_money
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant

__all__ = [
    "WebApp",
    "ensure_tables",
    "freeze_rental_tax",
    "rental_tax_percent",
    "serve",
    "shop_settings",
]

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ENCODINGS = frozenset({"utf-8", "windows-1256"})
_MAX_BODY = 16 * 1024 * 1024
_RESERVATION = re.compile(
    r"^/reservations/(\d+)/(checkout|cancel|modify|return|pay|correct-payment"
    r"|refund-deposit|invoice)$"
)
_IMPORT = re.compile(r"^/import/(customers|bookings)/(preview|apply)$")
_CUSTOMER = re.compile(r"^/customers/([A-Za-z0-9._-]+)/(edit|block|unblock)$")
Form = Mapping[str, str]
Files = Mapping[str, tuple[str, bytes]]


def ensure_tables(store: Store) -> None:
    store.connection.execute(
        "CREATE TABLE IF NOT EXISTS shop_settings (id INTEGER PRIMARY KEY CHECK (id = 1), "
        "name TEXT NOT NULL, timezone TEXT NOT NULL, currency TEXT NOT NULL, "
        "tax_percent INTEGER NOT NULL, terms_days INTEGER NOT NULL, updated_at TEXT NOT NULL)"
    )
    store.connection.execute(
        "CREATE TABLE IF NOT EXISTS import_files (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, "
        "sha256 TEXT NOT NULL UNIQUE, reference TEXT, created_count INTEGER NOT NULL, "
        "actor TEXT NOT NULL, imported_at TEXT NOT NULL)"
    )
    # The tax rate each rental's invoice was issued at. An invoice is a
    # document already handed to the customer: changing the shop tax
    # percent afterwards must not rewrite its total or invent a
    # negative balance on a paid invoice, so the rate is frozen per
    # rental when the kit goes out (and, for rentals that predate the
    # freeze, at the rate in force just before the shop rate changes).
    store.connection.execute(
        "CREATE TABLE IF NOT EXISTS rental_tax ("
        "rental_id INTEGER PRIMARY KEY REFERENCES rentals(id), "
        "tax_percent INTEGER NOT NULL CHECK (tax_percent BETWEEN 0 AND 100), "
        "frozen_at TEXT NOT NULL)"
    )


def freeze_rental_tax(store: Store, rental_id: int, tax_percent: int) -> None:
    """Pin a rental's invoice to a tax rate; the first pin wins."""
    ensure_tables(store)
    store.connection.execute(
        "INSERT OR IGNORE INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (?, ?, ?)",
        (rental_id, tax_percent, format_instant(utc_now())),
    )


def rental_tax_percent(store: Store, rental_id: int, fallback: int) -> int:
    """The rate a rental's invoice carries: its frozen rate, else the shop's."""
    ensure_tables(store)
    row = store.fetch_one("SELECT tax_percent FROM rental_tax WHERE rental_id = ?", (rental_id,))
    return int(row["tax_percent"]) if row is not None else fallback


def shop_settings(store: Store) -> dict[str, Any] | None:
    """The stored shop setup, or None when the shop is not set up yet."""
    ensure_tables(store)
    return store.fetch_one(
        "SELECT name, timezone, currency, tax_percent, terms_days FROM shop_settings WHERE id = 1"
    )


def _required(form: Form, field: str, label: str) -> str:
    value = form.get(field, "").strip()
    if not value:
        raise ValidationError(f"{label} is required", code="missing_field")
    return value


def _int_field(form: Form, field: str, label: str, *, low: int, high: int) -> int:
    text = _required(form, field, label)
    try:
        value = int(text, 10)
    except ValueError:
        raise ValidationError(f"{label} must be a whole number", code="bad_int") from None
    if not low <= value <= high:
        raise ValidationError(f"{label} must be between {low} and {high}", code="bad_int")
    return value


def _money_field(form: Form, field: str, label: str, *, default_cents: int | None = None) -> int:
    text = form.get(field, "").strip()
    if not text:
        if default_cents is not None:
            return default_cents
        raise ValidationError(f"{label} is required", code="missing_field")
    return parse_money(text, field=label)


def _save_settings(store: Store, actor: str, form: Form) -> dict[str, Any]:
    name = _required(form, "name", "shop name")
    tz_name = _required(form, "timezone", "timezone")
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValidationError(
            f"timezone {tz_name!r} is not an IANA timezone name, for example Africa/Cairo",
            code="bad_timezone",
        ) from None
    currency = _required(form, "currency", "currency").upper()
    if len(currency) != 3 or not currency.isalpha() or not currency.isascii():
        raise ValidationError(
            "currency must be a three-letter code, for example EGP", code="bad_currency"
        )
    tax = _int_field(form, "tax_percent", "tax percent", low=0, high=100)
    terms = _int_field(form, "terms_days", "payment terms (days)", low=0, high=365)
    ensure_tables(store)
    previous = shop_settings(store)
    if previous is not None and str(previous["timezone"]) != tz_name:
        # Booking days and money events are stored as instants read
        # in the shop timezone: a checkout typed just after midnight
        # on the first of a month belongs to that month only under
        # the timezone it was typed in. Relabelling the shop would
        # move recorded money across month boundaries and shift
        # every live booking day, so once a live booking or any
        # recorded payment exists the timezone is part of the
        # record, not a preference. A cancelled or expired booking
        # with no money taken holds neither, so correcting a
        # mistaken timezone after one still saves; money paid on
        # account towards its deposit counts even after cancelling.
        records = store.fetch_one(
            "SELECT (SELECT COUNT(*) FROM reservations "
            "WHERE status NOT IN ('cancelled', 'expired')) "
            "+ (SELECT COUNT(*) FROM payments) "
            "+ (SELECT COUNT(*) FROM deposit_instalment_payments) AS n"
        )
        count = int(records["n"]) if records is not None else 0
        if count:
            raise ConflictError(
                f"timezone cannot change from {previous['timezone']} to "
                f"{tz_name}: {count} live booking/payment record(s) "
                "already exist and their days and money were recorded in "
                f"{previous['timezone']} shop time; changing it would "
                "move recorded money across month boundaries. Nothing "
                f"was saved — keep {previous['timezone']}, or start a "
                "new database for a shop in another timezone",
                code="timezone_locked",
            )
    if previous is not None and str(previous["currency"]) != currency:
        # Amounts are stored as bare cents in the shop currency; there
        # is no conversion. Once a booking is quoted or a rental exists
        # its quote or invoice was issued in the old currency, and
        # relabelling it at the same numbers would rewrite a document
        # the customer already holds. Money recorded without either
        # (a deposit paid on account) is held in the old currency too,
        # including instalment-plan money left on a cancelled booking.
        issued = store.fetch_one(
            "SELECT (SELECT COUNT(*) FROM rentals) "
            "+ (SELECT COUNT(*) FROM reservations WHERE status != 'cancelled') "
            "+ (SELECT COUNT(*) FROM payments) "
            "+ (SELECT COUNT(*) FROM deposit_instalment_payments) AS n"
        )
        count = int(issued["n"]) if issued is not None else 0
        if count:
            raise ConflictError(
                f"currency cannot change from {previous['currency']} to "
                f"{currency}: {count} booking(s), rental(s) or payment(s) "
                f"already exist and their quotes and invoices were issued "
                f"in {previous['currency']} at these "
                "amounts; changing the code would relabel them without "
                f"converting anything. Nothing was saved — keep "
                f"{previous['currency']}, or start a new database for a "
                "shop trading in another currency",
                code="currency_locked",
            )
    with store.transaction() as conn:
        if previous is not None and int(previous["tax_percent"]) != tax:
            # Every rental already out was invoiced (or will be) at the
            # rate in force until now; pin any not yet pinned to that
            # old rate before the new one takes over, so a legitimate
            # rate change never rewrites an issued or paid invoice.
            # Bookings not yet checked out have no rental row and take
            # the new rate when the kit goes out.
            conn.execute(
                "INSERT OR IGNORE INTO rental_tax(rental_id, tax_percent, frozen_at) "
                "SELECT id, ?, ? FROM rentals",
                (int(previous["tax_percent"]), format_instant(utc_now())),
            )
        conn.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, terms_days, "
            "updated_at) VALUES (1, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "name = excluded.name, timezone = excluded.timezone, currency = excluded.currency, "
            "tax_percent = excluded.tax_percent, terms_days = excluded.terms_days, "
            "updated_at = excluded.updated_at",
            (name, tz_name, currency, tax, terms, format_instant(utc_now())),
        )
        store.audit(actor, "shop.setup", "shop", 1, f"{name} {currency} {tz_name}")
    saved = shop_settings(store)
    assert saved is not None
    return saved


def _parse_form(headers: Form, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    content_type = headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        fields: dict[str, str] = {}
        for name, value in parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True):
            # The booking form ticks one box per asset under one name;
            # join those, and only those, instead of keeping the last.
            if name == "asset_codes" and fields.get(name):
                fields[name] = f"{fields[name]},{value}"
            else:
                fields[name] = value
        return fields, {}
    boundary = ""
    for part in content_type.split(";"):
        if part.strip().startswith("boundary="):
            boundary = part.strip()[len("boundary=") :].strip().strip('"')
    if not boundary:
        raise ValidationError("upload is missing its form boundary", code="bad_upload")
    form: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for chunk in body.split(b"--" + boundary.encode()):
        chunk = chunk.removeprefix(b"\r\n").removesuffix(b"\r\n")
        head, sep, content = chunk.partition(b"\r\n\r\n")
        if not sep or chunk == b"--":
            continue
        disposition = next(
            (
                line
                for line in head.decode("utf-8", "replace").split("\r\n")
                if line.lower().startswith("content-disposition:")
            ),
            "",
        )
        params = dict(re.findall(r'(\w+)="([^"]*)"', disposition))
        if params.get("name"):
            if "filename" in params:
                files[params["name"]] = (params["filename"], content)
            elif params["name"] == "asset_codes" and form.get("asset_codes"):
                form["asset_codes"] += "," + content.decode("utf-8", "replace")
            else:
                form[params["name"]] = content.decode("utf-8", "replace")
    return form, files


def _host_allowed(headers: Form, method: str = "GET") -> bool:
    host = headers.get("host", "").strip().lower()
    # The port this request was addressed to, from its Host header:
    # the screen's own port. An Origin or Referer on this computer
    # but another port is another program, not this screen, however
    # local its hostname looks. No port in the Host means the
    # browser addressed the default http port.
    server_port: int | None = None
    if host:
        name = host[1:].split("]")[0] if host.startswith("[") else host.split(":")[0]
        if name not in _LOCAL_HOSTS:
            return False
        _name, colon, port_text = host.rpartition(":")
        if colon and not host.endswith("]"):
            if not port_text.isdigit():
                return False
            server_port = int(port_text)
        else:
            server_port = 80

    def own_url(value: str) -> bool:
        parsed = urlparse(value)
        if parsed.scheme != "http" or (parsed.hostname or "") not in _LOCAL_HOSTS:
            return False
        try:
            port = parsed.port
        except ValueError:
            return False
        return server_port is None or (port or 80) == server_port

    origin = headers.get("origin", "").strip()
    if origin and not own_url(origin):
        return False
    if method == "POST":
        # A mutating form must be the screen's own. Browsers label a
        # form sent from another site in fetch metadata even when no
        # Origin rides along, and a foreign Referer says the same;
        # either signal alone refuses, token or no token. Only
        # "same-origin" is this form: "none" is a typed or
        # bookmarked navigation, which never posts this form. A GET
        # is left alone: following a link here is cross-site by nature.
        fetch_site = headers.get("sec-fetch-site", "").strip().lower()
        if fetch_site and fetch_site != "same-origin":
            return False
        referer = headers.get("referer", "").strip()
        if referer and not own_url(referer):
            return False
    return True


def _moment(form: Form, label: str, zone: ZoneInfo) -> datetime:
    """The form's datetime-local ``at`` in shop time; blank means now."""
    text = form.get("at", "").strip()
    if not text:
        return datetime.now(zone)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        raise ValidationError(f"{label} is not a date and time", code="bad_time") from None
    return parsed.replace(tzinfo=zone) if parsed.tzinfo is None else parsed.astimezone(zone)


def _day(form: Form, field: str, label: str) -> date:
    try:
        return date.fromisoformat(_required(form, field, label))
    except ValueError:
        raise ValidationError(f"{label} is not a date", code="bad_date") from None


def _day_window(form: Form, zone: ZoneInfo) -> tuple[datetime, datetime, int]:
    """Start and return days as the bookings import reads them: the return
    day is inclusive, hire charged for the days between the two dates."""
    starts, ends = _day(form, "starts_on", "start day"), _day(form, "ends_on", "return day")
    if ends <= starts:
        raise ValidationError("return day must be after the start day", code="bad_window")
    return (
        datetime.combine(starts, time.min, tzinfo=zone),
        datetime.combine(ends + timedelta(days=1), time.min, tzinfo=zone),
        (ends - starts).days,
    )


def _money(cents: int, settings: Mapping[str, Any] | None) -> str:
    return f"{format_money(cents)} {settings['currency'] if settings else ''}".strip()


class _PreviewRefused(KitwardError):
    # An all-wrong preview: shown with its row errors, never applicable.

    def __init__(self, message: str, preview: dict[str, Any]) -> None:
        super().__init__(message, code="nothing_to_apply")
        self.preview = preview


class WebApp:
    def __init__(self, db_path: str | Path, actor: str = "counter") -> None:
        self.db_path, self.actor = Path(db_path), actor
        self.token = secrets.token_urlsafe(32)
        self._previews: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = threading.Lock()

    def handle(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes | str
    ) -> tuple[int, str]:
        with self._lock:
            try:
                return self._handle(method.upper(), path, headers, body)
            except sqlite3.Error as error:
                # A database that cannot be read (missing table or
                # column, corrupt page) is an error on screen, never
                # an empty shop and never a dropped connection.
                return 500, self._plain(
                    f"The database could not be read: {error}. This is a "
                    "read error, not an empty shop — restore a backup or "
                    "repair the database file, then reload."
                )
            except KitwardError as error:
                if error.code not in ("db_schema", "db_open") and not (
                    error.code.endswith("_read_failed")
                ):
                    raise
                return 500, self._plain(
                    f"The database could not be read: {error.message}. "
                    "This is a read error, not an empty shop — restore a "
                    "backup or repair the database file, then reload."
                )

    def _handle(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes | str
    ) -> tuple[int, str]:
        clean = {str(k).lower(): str(v) for k, v in headers.items()}
        route = urlparse(path).path.rstrip("/") or "/"
        form: Form | None = None
        raw = body.encode() if isinstance(body, str) else body
        if not _host_allowed(clean, method):
            return 403, self._plain("This page is only served to this computer.")
        if len(raw) > _MAX_BODY:
            return 413, self._plain("That upload is too large.")
        try:
            if method == "GET":
                return self._get(route)
            if method != "POST":
                return 405, self._plain("That method is not used here.")
            form, files = _parse_form(clean, raw)
            if not secrets.compare_digest(form.get("token", ""), self.token):
                return 403, self._plain("This form is stale; reload the page and retry.")
            if route == "/restore":
                return self._restore(form)
            with Store.open(self.db_path) as store:
                ensure_tables(store)
                message, preview = self._dispatch(store, route, form, files)
                return 200, self._render(store, message=message, preview=preview)
        except _PreviewRefused as refused:
            with Store.open(self.db_path) as store:
                ensure_tables(store)
                return 200, self._render(store, error=refused.message, preview=refused.preview)
        except KitwardError as error:
            if error.code in ("db_schema", "db_open") or error.code.endswith("_read_failed"):
                raise
            # A refused asset or booking keeps its typed values on the
            # form, so only the wrong field needs correcting.
            customer_values = form if route == "/customer" else None
            if form is not None and (match := _CUSTOMER.match(route)) and match.group(2) == "edit":
                # A refused customer edit keeps its typed values, like
                # a refused asset, so only the wrong field is retyped.
                customer_values = {**form, "customer_code": match.group(1)}
            return self._error_page(
                error,
                asset_values=form if route == "/asset" else None,
                booking_values=form if route == "/booking" else None,
                customer_values=customer_values,
            )

    def _plain(self, text: str) -> str:
        return (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>Kitward</title></head><body><p>{html.escape(text)}</p></body></html>"
        )

    def _render(
        self,
        store: Store,
        *,
        message: str = "",
        error: str = "",
        preview: dict[str, Any] | None = None,
        asset_values: Form | None = None,
        booking_values: Form | None = None,
        customer_values: Form | None = None,
    ) -> str:
        return webui_pages.render_day(
            store,
            token=self.token,
            message=message,
            error=error,
            preview=preview,
            asset_values=asset_values,
            booking_values=booking_values,
            customer_values=customer_values,
        )

    def _error_page(
        self,
        error: KitwardError,
        asset_values: Form | None = None,
        booking_values: Form | None = None,
        customer_values: Form | None = None,
    ) -> tuple[int, str]:
        status = {
            NotFoundError: 404,
            ConflictError: 409,
            StateError: 409,
            EnvironmentError_: 500,
        }.get(type(error), 400)
        try:
            with Store.open(self.db_path) as store:
                ensure_tables(store)
                return status, self._render(
                    store,
                    error=error.message,
                    asset_values=asset_values,
                    booking_values=booking_values,
                    customer_values=customer_values,
                )
        except (KitwardError, sqlite3.Error):
            return status, self._plain(error.message)

    def _get(self, route: str) -> tuple[int, str]:
        match = _RESERVATION.match(route)
        with Store.open(self.db_path) as store:
            ensure_tables(store)
            if route == "/":
                return 200, self._render(store)
            if match and match.group(2) == "invoice":
                return 200, self._invoice_page(store, int(match.group(1)))
            return 404, self._render(store, error="That page does not exist.")

    def _settings_or_refuse(self, store: Store) -> dict[str, Any]:
        settings = shop_settings(store)
        if settings is None:
            raise StateError(
                "set up the shop first (step 1): name, timezone, currency, "
                "tax percent and payment terms are all needed before trading",
                code="shop_not_setup",
            )
        return settings

    def _dispatch(
        self, store: Store, route: str, form: Form, files: Files
    ) -> tuple[str, dict[str, Any] | None]:
        if route == "/setup":
            saved = _save_settings(store, self.actor, form)
            return (
                f"Shop setup saved: {saved['name']} ({saved['timezone']}, "
                f"{saved['currency']}, tax {saved['tax_percent']}%, payment terms "
                f"{saved['terms_days']} days)."
            ), None
        if route == "/backup":
            return self._backup(store, form), None
        settings = self._settings_or_refuse(store)
        if match := _IMPORT.match(route):
            kind, step = match.groups()
            return (
                self._import_preview(store, kind, form, files)
                if step == "preview"
                else (self._import_apply(store, kind), None)
            )
        if match := _RESERVATION.match(route):
            return self._reservation_action(
                store, settings, int(match.group(1)), match.group(2), form
            ), None
        if route == "/depot":
            depot = registry_places.add_depot(
                store,
                self.actor,
                _required(form, "code", "depot code"),
                _required(form, "name", "depot name"),
                form.get("address", ""),
            )
            return f"Depot {depot['code']} ({depot['name']}) added.", None
        if route == "/category":
            category = registry_places.add_category(
                store,
                self.actor,
                _required(form, "code", "category code"),
                _required(form, "name", "category name"),
            )
            return f"Category {category['code']} ({category['name']}) added.", None
        if route == "/asset":
            asset = registry.add_asset(
                store,
                self.actor,
                _required(form, "code", "asset code"),
                _required(form, "name", "asset name"),
                _required(form, "category_code", "category"),
                _required(form, "depot_code", "depot"),
                _money_field(form, "daily_rate", "daily rate"),
                _money_field(form, "deposit", "deposit"),
                _money_field(form, "replacement", "replacement value"),
                serial=form.get("serial", ""),
            )
            return (
                f"Asset {asset['code']} ({asset['name']}) added at {asset['depot_code']}, "
                f"daily rate {_money(int(asset['daily_rate_cents']), settings)}."
            ), None
        if route == "/customer":
            with store.transaction():
                customer = customers.add_customer(
                    store,
                    self.actor,
                    _required(form, "code", "customer code"),
                    _required(form, "name", "customer name"),
                    contact=form.get("contact", ""),
                    credit_limit_cents=_money_field(
                        form, "credit_limit", "credit limit", default_cents=0
                    ),
                )
                if form.get("blocked") == "true":
                    customer = customers.set_customer_blocked(
                        store, self.actor, str(customer["code"]), True
                    )
            limit = int(customer["credit_limit_cents"])
            credit = (
                f"credit limit {_money(limit, settings)}" if limit else "no credit (limit 0.00)"
            )
            blocked = ", blocked" if customer["blocked"] else ""
            return (
                f"Customer {customer['code']} ({customer['name']}) added, {credit}{blocked}."
            ), None
        if route == "/booking":
            return self._create_booking(store, settings, form), None
        if match := _CUSTOMER.match(route):
            return self._customer_action(
                store, settings, match.group(1), match.group(2), form
            ), None
        raise NotFoundError("that action does not exist", code="no_route")

    def _customer_action(
        self, store: Store, settings: Mapping[str, Any], code: str, action: str, form: Form
    ) -> str:
        try:
            if action == "edit":
                customer = customers.update_customer(
                    store,
                    self.actor,
                    code,
                    _required(form, "name", "customer name"),
                    contact=form.get("contact", ""),
                    credit_limit_cents=_money_field(form, "credit_limit", "credit limit"),
                )
                state = "blocked" if customer["blocked"] else "active"
                return (
                    f"Customer {customer['code']} ({customer['name']}) saved: "
                    f"credit limit {_money(int(customer['credit_limit_cents']), settings)}, "
                    f"{state}."
                )
            customer = customers.set_customer_blocked(store, self.actor, code, action == "block")
        except sqlite3.Error as exc:
            # A customer row that cannot be read is an error, never an
            # empty customer list or a silent no-op.
            raise EnvironmentError_(
                f"customer {code} could not be read or saved ({exc}); "
                "nothing was changed — this is not an empty shop",
                code="customer_read_failed",
            ) from exc
        if action == "block":
            return (
                f"Customer {customer['code']} ({customer['name']}) blocked: "
                "new bookings and checkouts are refused; history is untouched."
            )
        return (
            f"Customer {customer['code']} ({customer['name']}) unblocked: "
            "new bookings and checkouts are allowed again."
        )

    def _create_booking(self, store: Store, settings: Mapping[str, Any], form: Form) -> str:
        starts_at, ends_at, days = _day_window(form, ZoneInfo(str(settings["timezone"])))
        codes = [
            c
            for c in re.split(
                r"[\s,]+", form.get("asset_code", "") + " " + form.get("asset_codes", "")
            )
            if c
        ]
        if not codes:
            raise ValidationError("tick at least one asset for the booking", code="empty_selection")
        # One transaction, as in the move form: a clash at confirmation
        # rolls the draft back too, so a refused booking leaves nothing
        # behind for the clerk to clean up.
        with store.transaction():
            created = bookings.create_reservation(
                store,
                self.actor,
                _required(form, "customer_code", "customer"),
                starts_at,
                ends_at,
                asset_codes=codes,
                quoted_days=days,
                note=form.get("note", ""),
            )
            confirmed = booking_lifecycle.confirm_reservation(store, self.actor, int(created["id"]))
        return (
            f"Booking {confirmed['id']} confirmed for {confirmed['customer_code']} "
            f"({', '.join(codes)}): {form['starts_on']} to {form['ends_on']} "
            f"shop time, {settings['timezone']}, {days} charged day(s), quoted "
            f"{_money(int(confirmed['quoted_cents']), settings)}, deposit "
            f"{_money(int(confirmed['deposit_cents']), settings)}."
        )

    def _reservation_action(
        self,
        store: Store,
        settings: Mapping[str, Any],
        reservation_id: int,
        action: str,
        form: Form,
    ) -> str:
        zone = ZoneInfo(str(settings["timezone"]))
        if action == "cancel":
            booking_lifecycle.cancel_reservation(store, self.actor, reservation_id)
            return f"Booking {reservation_id} cancelled; its assets are free again."
        if action == "modify":
            return self._modify(store, settings, reservation_id, form)
        if action == "checkout":
            row = store.fetch_one(
                "SELECT status, deposit_cents FROM reservations WHERE id = ?", (reservation_id,)
            )
            if row is None:
                raise NotFoundError(f"reservation {reservation_id} does not exist")
            if row["status"] != "confirmed":
                raise StateError(
                    f"booking {reservation_id} is {row['status']}; only a confirmed "
                    "booking can be checked out",
                    code="not_confirmed",
                )
            booking_deposit = int(row["deposit_cents"])
            # The counter figure is compared with what is still due
            # at the counter, not the whole agreed deposit: money
            # paid on account in instalments is already held.
            position = deposit_balance.checkout_deposit_position(store, reservation_id)
            counter_due = int(position["counter_due_cents"])
            held = _money_field(form, "deposit_held", "deposit held", default_cents=counter_due)
            confirmed = form.get("deposit_differs_ok", "").strip().lower() in {
                "true",
                "1",
                "yes",
                "on",
            }
            if held != counter_due and not confirmed:
                # A dropped digit here leaves the shop under-secured
                # with nothing on screen saying so; name the difference
                # and make the clerk confirm it is deliberate.
                due_name = (
                    "the deposit still due at the counter"
                    if int(position["paid_on_account_cents"])
                    else "the booking deposit"
                )
                if held < counter_due:
                    gap = f"{_money(counter_due - held, settings)} short of {due_name}"
                else:
                    gap = f"{_money(held - counter_due, settings)} more than {due_name}"
                raise ConflictError(
                    f"deposit held {_money(held, settings)} is {gap} of "
                    f"{_money(counter_due, settings)} on booking "
                    f"{reservation_id}; nothing was checked out — correct the "
                    'amount, or tick "Deposit held differs from the booking '
                    'deposit" on the check-out form to record the difference '
                    "deliberately",
                    code="deposit_differs",
                )
            rental = rentals.checkout(
                store,
                self.actor,
                reservation_id,
                _moment(form, "checked out at", zone),
                held,
                deposit_excess_ok=confirmed,
                pickup_name=form.get("pickup_name", "").strip() or None,
                pickup_timezone=str(settings["timezone"]) or None,
                deposit_method=form.get("deposit_method", "").strip(),
            )
            freeze_rental_tax(store, int(rental["id"]), int(settings["tax_percent"]))
            note = ""
            total_held = int(rental["deposit_held_cents"])
            # Against the agreed deposit: a negotiated instalment
            # plan total replaces the booking snapshot, so a plan
            # paid in full flags no shortfall.
            agreed_deposit = int(position["agreed_cents"])
            deposit_name = (
                "agreed deposit" if agreed_deposit != booking_deposit else "booking deposit"
            )
            if total_held < agreed_deposit:
                note = (
                    f" That is {_money(agreed_deposit - total_held, settings)} short "
                    f"of the {_money(agreed_deposit, settings)} {deposit_name}; "
                    "the shortfall stays flagged on the booking "
                    "until the deposit is refunded."
                )
            elif total_held > agreed_deposit:
                note = (
                    f" That is {_money(total_held - agreed_deposit, settings)} more "
                    f"than the {_money(agreed_deposit, settings)} {deposit_name}."
                )
            return (
                f"Checked out: rental {rental['id']} for booking {reservation_id}, deposit "
                f"held {_money(int(rental['deposit_held_cents']), settings)}.{note}"
            )
        rental_id = self._rental_for(store, reservation_id, form)
        if action == "return":
            row = store.fetch_one("SELECT status FROM rentals WHERE id = ?", (rental_id,))
            if row is None or row["status"] != "out":
                raise StateError(
                    f"rental {rental_id} is not out; it cannot be returned", code="not_out"
                )
            returned = rentals.return_rental(
                store,
                self.actor,
                rental_id,
                _moment(form, "returned at", zone),
                damage_cents=_money_field(form, "damage", "damage charge", default_cents=0),
                cleaning_cents=_money_field(form, "cleaning", "cleaning charge", default_cents=0),
                note=form.get("note", ""),
            )
            # The invoice is issued on return; pin its tax rate even
            # when the checkout happened outside this screen.
            freeze_rental_tax(store, rental_id, int(settings["tax_percent"]))
            extra = sum(int(c["amount_cents"]) for c in returned["charges_added"])
            return f"Rental {rental_id} returned" + (
                f" with {_money(extra, settings)} of extra charges."
                if extra
                else " with no extra charges."
            )
        if action == "pay":
            return self._pay(store, settings, reservation_id, rental_id, form)
        if action == "correct-payment":
            return self._correct_payment(store, settings, reservation_id, rental_id, form)
        if action == "refund-deposit":
            row = store.fetch_one(
                "SELECT status, deposit_held_cents FROM rentals WHERE id = ?", (rental_id,)
            )
            if row is None or row["status"] != "returned":
                raise StateError(
                    "the deposit is refunded only after the rental is returned", code="not_returned"
                )
            # Still refundable, not merely held less marker refunds:
            # deposit kept against the balance is already spent.
            remaining = int(ledger.rental_statement(store, rental_id)["deposit_remaining_cents"])
            amount = _money_field(form, "amount", "refund amount", default_cents=remaining)
            refund = ledger.refund_deposit(
                store, self.actor, rental_id, amount, method=form.get("method", "")
            )
            return (
                f"Deposit refund of {_money(amount, settings)} recorded; "
                f"{_money(int(refund['deposit_remaining_cents']), settings)} of the "
                "deposit remains held."
            )
        raise NotFoundError("that action does not exist", code="no_route")

    def _rental_for(self, store: Store, reservation_id: int, form: Form) -> int:
        row = store.fetch_one(
            "SELECT id FROM rentals WHERE reservation_id = ? ORDER BY id DESC LIMIT 1",
            (reservation_id,),
        )
        if row is None:
            raise StateError(f"booking {reservation_id} has no rental yet", code="no_rental")
        claimed = form.get("rental_id", "").strip()
        if claimed and claimed != str(row["id"]):
            raise ValidationError(
                "that rental does not belong to this booking", code="rental_mismatch"
            )
        return int(row["id"])

    def _modify(
        self, store: Store, settings: Mapping[str, Any], reservation_id: int, form: Form
    ) -> str:
        old = bookings.get_reservation(store, reservation_id)
        if old["status"] != "confirmed":
            raise StateError(
                f"booking {reservation_id} is {old['status']}; only a confirmed "
                "booking can be moved",
                code="not_confirmed",
            )
        starts_at, ends_at, days = _day_window(form, ZoneInfo(str(settings["timezone"])))
        # The move is a correction of the booked document, so it is
        # priced on the booked terms (snapshotted rates, deposit and
        # pricing rule), never on today's catalogue; one transaction,
        # so a clash rolls the whole move back.
        confirmed = bookings.move_reservation(
            store, self.actor, reservation_id, starts_at, ends_at, quoted_days=days
        )
        return (
            f"Booking {reservation_id} moved to booking {confirmed['id']}: "
            f"{form['starts_on']} to {form['ends_on']}, quoted "
            f"{_money(int(confirmed['quoted_cents']), settings)}."
        )

    def _due_cents(self, store: Store, settings: Mapping[str, Any], rental_id: int) -> int:
        """What this rental's invoice still asks for, tax included.

        Taxed at the rate the invoice was issued at, not today's shop
        rate: a later rate change must not move a balance already
        quoted or partly paid.
        """
        invoice = invoices.build_invoice(
            store,
            rental_id,
            tax_percent=rental_tax_percent(store, rental_id, int(settings["tax_percent"])),
            payment_terms_days=int(settings["terms_days"]),
        )
        return int(invoice["balance_due_cents"])

    def _pay(
        self,
        store: Store,
        settings: Mapping[str, Any],
        reservation_id: int,
        rental_id: int,
        form: Form,
    ) -> str:
        row = store.fetch_one(
            "SELECT c.code AS code FROM reservations r JOIN customers c "
            "ON c.id = r.customer_id WHERE r.id = ?",
            (reservation_id,),
        )
        if row is None:
            raise NotFoundError(f"reservation {reservation_id} does not exist")
        code = str(row["code"])
        # Money changing hands settles the invoice at today's rate if
        # it was never pinned (checkout outside this screen).
        freeze_rental_tax(store, rental_id, int(settings["tax_percent"]))
        due = self._due_cents(store, settings, rental_id)
        if due <= 0:
            raise StateError(
                f"customer {code} owes nothing on this booking, tax "
                "included; there is no balance to pay",
                code="nothing_owed",
            )
        amount = _money_field(form, "amount", "payment amount", default_cents=due)
        if amount > due:
            # An extra digit must not become a recorded overpayment the
            # screen cannot undo; name the excess and record nothing.
            raise ConflictError(
                f"payment of {_money(amount, settings)} is "
                f"{_money(amount - due, settings)} more than the "
                f"{_money(due, settings)} balance due including tax on this "
                "booking; nothing was recorded — enter "
                f"{_money(due, settings)} or less, or check the amount "
                "for an extra digit",
                code="overpayment",
            )
        ledger.record_payment(
            store,
            self.actor,
            code,
            amount,
            rental_id=rental_id,
            method=form.get("method", ""),
            note=form.get("note", ""),
        )
        return (
            f"Payment of {_money(amount, settings)} recorded for {code}; balance due "
            f"including tax now "
            f"{_money(self._due_cents(store, settings, rental_id), settings)}."
        )

    def _correct_payment(
        self,
        store: Store,
        settings: Mapping[str, Any],
        reservation_id: int,
        rental_id: int,
        form: Form,
    ) -> str:
        """Undo a payment recorded by mistake, in whole or in part."""
        row = store.fetch_one(
            "SELECT c.code AS code FROM reservations r JOIN customers c "
            "ON c.id = r.customer_id WHERE r.id = ?",
            (reservation_id,),
        )
        if row is None:
            raise NotFoundError(f"reservation {reservation_id} does not exist")
        code = str(row["code"])
        statement = ledger.rental_statement(store, rental_id)
        paid = int(statement["payments_cents"])
        applied_before = int(statement["deposit_applied_cents"])
        if paid <= 0:
            raise StateError(
                f"no payment is recorded on this booking for {code}; there is nothing to correct",
                code="nothing_paid",
            )
        amount = _money_field(form, "amount", "correction amount")
        if amount > paid:
            raise ConflictError(
                f"correction of {_money(amount, settings)} is more than the "
                f"{_money(paid, settings)} recorded as paid on this booking; "
                "nothing was recorded — enter "
                f"{_money(paid, settings)} or less",
                code="correction_exceeds_paid",
            )
        ledger.record_payment(
            store,
            self.actor,
            code,
            amount,
            kind="refund",
            rental_id=rental_id,
            method=form.get("method", ""),
            note="payment correction",
        )
        released = applied_before - int(
            ledger.rental_statement(store, rental_id)["deposit_applied_cents"]
        )
        note = (
            f" {_money(released, settings)} of deposit kept against the "
            "balance is refundable again."
            if released > 0
            else ""
        )
        return (
            f"Payment correction of {_money(amount, settings)} recorded for "
            f"{code}; balance due including tax now "
            f"{_money(self._due_cents(store, settings, rental_id), settings)}."
            f"{note}"
        )

    def _invoice_page(self, store: Store, reservation_id: int) -> str:
        settings = self._settings_or_refuse(store)
        rental_id = self._rental_for(store, reservation_id, {})
        invoice = invoices.build_invoice(
            store,
            rental_id,
            tax_percent=rental_tax_percent(store, rental_id, int(settings["tax_percent"])),
            payment_terms_days=int(settings["terms_days"]),
        )
        esc, customer = html.escape, invoice["customer"]
        issued = webui_pages.shop_time_text(invoice["issued_at"], str(settings["timezone"]))
        due = webui_pages.shop_time_text(invoice["due_date"], str(settings["timezone"]))
        lines = "".join(
            f"<tr><td>{esc(str(line['label']))}</td><td>{line['count']}</td>"
            f"<td>{_money(int(line['amount_cents']), settings)}</td></tr>"
            for line in invoice["lines"]
        )
        return (
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f"<title>Invoice {esc(invoice['invoice_number'])}</title></head><body>"
            f"<h1>{esc(str(settings['name']))}</h1><h2>Invoice {esc(invoice['invoice_number'])}"
            f"</h2><p>Customer: {esc(str(customer['code']))} ({esc(str(customer['name']))})"
            f"<br>Issued: {esc(issued)}<br>Due: {esc(due)} "
            f"({invoice['payment_terms_days']} days)</p>"
            f"<table><tr><th>Charge</th><th>Count</th><th>Amount</th></tr>{lines}</table>"
            f"<p>Subtotal {_money(int(invoice['subtotal_cents']), settings)}<br>"
            f"Tax {invoice['tax_percent']}%: {_money(int(invoice['tax_cents']), settings)}<br>"
            f"Total {_money(int(invoice['total_cents']), settings)}<br>"
            f"Paid {_money(int(invoice['payments_applied_cents']), settings)}<br>"
            f"<strong>Balance due {_money(int(invoice['balance_due_cents']), settings)}"
            '</strong></p><p><a href="/">Back to the rental day</a></p></body></html>'
        )

    def _import_preview(
        self, store: Store, kind: str, form: Form, files: Files
    ) -> tuple[str, dict[str, Any]]:
        filename, raw = files.get("file", ("", b""))
        if not filename or not raw:
            raise ValidationError("choose a CSV file to preview", code="missing_file")
        encoding = _required(form, "encoding", "file encoding").lower()
        if encoding not in _ENCODINGS:
            raise ValidationError(
                "file encoding must be utf-8 or windows-1256", code="bad_encoding"
            )
        named_file = importing.named_binary_file(raw)
        if named_file is not None:
            raise ValidationError(
                f"this file is {named_file}, not CSV text; "
                "export the data as CSV and preview it again",
                code="bad_file",
            )
        for label, looks_like in (
            ("UTF-32", importing.looks_like_utf32),
            ("UTF-16", importing.looks_like_utf16),
        ):
            if looks_like(raw):
                raise ValidationError(
                    f"this file looks like {label} text; re-save it as UTF-8 and preview it again",
                    code="bad_encoding",
                )
        try:
            text = raw.decode(encoding)  # strict: never replace characters
        except UnicodeDecodeError:
            other = "windows-1256" if encoding == "utf-8" else "utf-8"
            raise ValidationError(
                f"this file is not valid {encoding} text; if it was saved "
                f"as {other}, choose {other} and preview again",
                code="bad_encoding",
            ) from None
        date_format = (
            _required(form, "date_format", "date format in the file")
            if kind == "bookings"
            else None
        )
        digest = hashlib.sha256(raw).hexdigest()
        self._refuse_imported(store, digest)
        result = self._run_import(store, kind, text, date_format, dry_run=True)
        created = int(result["imported"] if kind == "customers" else result["booked"])
        preview: dict[str, Any] = {
            "kind": kind,
            "lines": text.removeprefix("\ufeff").splitlines()[:3],
            "result": result,
            "can_apply": created > 0,
            "reference": filename,
            "filename": filename,
            "encoding": encoding,
            "date_format": date_format,
        }
        self._previews[(self.token, kind)] = {**preview, "text": text, "sha256": digest}
        noun = "customer(s)" if kind == "customers" else "booking(s)"
        errors = len(result["errors"])
        if created == 0:
            raise _PreviewRefused(
                f"Nothing would be applied: no {noun} in {filename} can be "
                f"imported ({errors} row error(s) below). Fix the file and "
                "preview it again.",
                preview,
            )
        return (
            f"Preview only, nothing imported yet: {created} {noun} would be created from "
            f"{filename}, {errors} row(s) would be skipped. Check the first lines, then "
            "apply."
        ), preview

    def _import_apply(self, store: Store, kind: str) -> str:
        staged = self._previews.get((self.token, kind))
        if staged is None:
            raise StateError(
                "preview the file first; there is no staged preview to apply", code="no_preview"
            )
        if not staged["can_apply"]:
            raise StateError(
                "nothing would be applied from that preview; fix the file and preview it again",
                code="nothing_to_apply",
            )
        self._refuse_imported(store, str(staged["sha256"]))
        result = self._run_import(
            store, kind, str(staged["text"]), staged["date_format"], dry_run=False
        )
        created = int(result["imported"] if kind == "customers" else result["booked"])
        del self._previews[(self.token, kind)]
        noun = "customer(s)" if kind == "customers" else "booking(s)"
        if created == 0:
            return f"Nothing was applied: no {noun} could be imported from {staged['filename']}."
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO import_files(kind, sha256, reference, created_count, actor, "
                "imported_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    kind,
                    staged["sha256"],
                    staged["reference"],
                    created,
                    self.actor,
                    format_instant(utc_now()),
                ),
            )
        detail = "".join(f" Row {e['row']}: {e['message']}" for e in result["errors"][:5])
        return (
            f"Imported {created} {noun} from {staged['filename']}; "
            f"{len(result['errors'])} row(s) skipped.{detail}"
        )

    def _refuse_imported(self, store: Store, digest: str) -> None:
        ensure_tables(store)
        row = store.fetch_one(
            "SELECT kind, reference, imported_at FROM import_files WHERE sha256 = ?", (digest,)
        )
        if row is not None:
            settings = shop_settings(store)
            imported_at = webui_pages.shop_time_text(
                row["imported_at"], str(settings["timezone"]) if settings else ""
            )
            raise ConflictError(
                f"this exact file was already imported as {row['kind']} "
                f"({row['reference']}) at {imported_at}; it will not "
                "be imported twice",
                code="already_imported",
            )

    def _run_import(
        self, store: Store, kind: str, text: str, date_format: str | None, *, dry_run: bool
    ) -> dict[str, Any]:
        if kind == "customers":
            rows = importing.parse_import_rows(text, "csv")
            return importing.import_records(
                store,
                self.actor,
                "customers",
                [record for _n, record in rows],
                row_numbers=[n for n, _r in rows],
                dry_run=dry_run,
            )
        return bookings_import.import_bookings_csv(
            store, self.actor, text, date_format=date_format, dry_run=dry_run
        )

    def _backup(self, store: Store, form: Form) -> str:
        destination = _required(form, "destination", "backup file path")
        result = backup.backup_database(store, destination, overwrite=False)
        return (
            f"Backed up to {result['path']} ({result['bytes']} bytes), "
            "shop setup and import history included."
        )

    def _restore(self, form: Form) -> tuple[int, str]:
        source = _required(form, "source", "backup file to restore from")
        destination = _required(form, "destination", "restore to file path")
        overwrite = form.get("overwrite", "").strip().lower() in {"true", "1", "yes", "on"}
        try:
            result = backup.restore_database(source, destination, overwrite=overwrite)
        except KitwardError as error:
            if error.code != "destination_exists" or overwrite:
                raise
            # Name the box on this screen that allows replacing the file;
            # "already exists" alone does not say how to proceed.
            raise type(error)(
                f"destination {destination} already exists; tick "
                '"Overwrite the destination if it already exists" to replace '
                "it, or restore to a different file path",
                code=error.code,
            ) from error
        live = Path(destination).resolve() == self.db_path.resolve()
        if live:  # stale sidecars must not replay over the restored file
            for suffix in ("-wal", "-shm", "-journal"):
                Path(f"{self.db_path}{suffix}").unlink(missing_ok=True)
        with Store.open(self.db_path) as store:
            ensure_tables(store)
            note = (
                "This is now the live database, shop setup included."
                if live
                else "The live database was not changed; restart Kitward with "
                f"--db {destination} to work in the restored file."
            )
            return 200, self._render(
                store,
                message=f"Restored {source} to {result['path']} ({result['bytes']} bytes). {note}",
            )


def serve(db_path: str | Path, port: int = 8767, actor: str = "counter") -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise ValidationError("port must be between 0 and 65535", code="bad_port")
    app = WebApp(db_path, actor=actor)

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            status, page = app.handle(method, self.path, dict(self.headers), body)
            payload = page.encode()
            self.send_response(status)
            for name, value in (
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Length", str(len(payload))),
                ("Cache-Control", "no-store"),
                ("X-Content-Type-Options", "nosniff"),
                (
                    "Content-Security-Policy",
                    "default-src 'none'; "
                    "style-src 'unsafe-inline'; form-action 'self'; "
                    "base-uri 'none'",
                ),
            ):
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._answer("GET")

        def do_POST(self) -> None:
            self._answer("POST")

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(
        f"Kitward counter screen: http://127.0.0.1:{server.server_address[1]}/ (Ctrl+C to stop)",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        server.server_close()
    return 0
