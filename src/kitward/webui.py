"""The counter screen: one local web page over the same services as the CLI.

Every form on the page rendered by :mod:`kitward.webui_pages` posts back
here and is dispatched to the same domain services the command line
calls, so pricing, overlap checks, ledger rules and import row errors
are never reimplemented for the screen. The server binds 127.0.0.1 only,
each form carries a per-process token, and a POST with a foreign Host or
Origin — including this computer on a different port, which is another
program, not this screen — or with fetch metadata that is not
same-origin, or a foreign Referer, even with no Origin at all, is
refused. The read-only ``/trend`` page beside it shows any scoped
trend report by metric and scope dropdowns, calling the same report
functions as the CLI. Shop setup is explicit, in this module's own
``shop_settings`` table: name, timezone, currency, tax percent and
payment terms are all required, none silently defaulted, and trading
refuses until setup exists. CSV imports are preview-then-apply: preview
is a dry run, the decoded text is staged server-side keyed by token and
kind, apply replays it, and a file whose hash is in ``import_files`` is
refused at both steps.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import re
import secrets
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, time, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TypeVar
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
    webui_trend,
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
_Result = TypeVar("_Result")


def ensure_tables(store: Store) -> None:
    for statement in (
        "CREATE TABLE IF NOT EXISTS shop_settings (id INTEGER PRIMARY KEY CHECK (id = 1), "
        "name TEXT NOT NULL, timezone TEXT NOT NULL, currency TEXT NOT NULL, "
        "tax_percent INTEGER NOT NULL, terms_days INTEGER NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS import_files (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, "
        "sha256 TEXT NOT NULL UNIQUE, reference TEXT, created_count INTEGER NOT NULL, "
        "actor TEXT NOT NULL, imported_at TEXT NOT NULL)",
        # The tax rate each rental's invoice was issued at. An invoice is a
        # document already handed to the customer: changing the shop tax
        # percent afterwards must not rewrite its total or invent a
        # negative balance on a paid invoice, so the rate is frozen per
        # rental when the kit goes out (and, for rentals that predate the
        # freeze, at the rate in force just before the shop rate changes).
        "CREATE TABLE IF NOT EXISTS rental_tax ("
        "rental_id INTEGER PRIMARY KEY REFERENCES rentals(id), "
        "tax_percent INTEGER NOT NULL CHECK (tax_percent BETWEEN 0 AND 100), "
        "frozen_at TEXT NOT NULL)",
    ):
        store.connection.execute(statement)


def freeze_rental_tax(store: Store, rental_id: int, tax_percent: int) -> None:
    """Pin a rental's invoice to a tax rate; the first pin wins."""
    ensure_tables(store)
    store.connection.execute(
        "INSERT OR IGNORE INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (?, ?, ?)",
        (rental_id, tax_percent, _now_text()),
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


def _missing(label: str) -> ValidationError:
    """The refusal every blank required field on the screen raises."""
    return ValidationError(f"{label} is required", code="missing_field")


def _bad_encoding(message: str) -> ValidationError:
    """The refusal every unreadable import file encoding raises."""
    return ValidationError(message, code="bad_encoding")


def _required(form: Form, field: str, label: str) -> str:
    value = form.get(field, "").strip()
    if not value:
        raise _missing(label)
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
        raise _missing(label)
    return parse_money(text, field=label)


def _locked_record_count(store: Store, *counts: str) -> int:
    """Live records a settings change would relabel, money included.

    The caller's counts cover bookings and rentals; recorded money
    (payments and deposit instalments) always counts, whichever
    setting is being locked.
    """
    parts = (
        *counts,
        "(SELECT COUNT(*) FROM payments)",
        "(SELECT COUNT(*) FROM deposit_instalment_payments)",
    )
    row = store.fetch_one("SELECT " + " + ".join(parts) + " AS n")
    return int(row["n"]) if row is not None else 0


def _refuse_locked_setting(
    store: Store,
    *,
    setting: str,
    old: str,
    new: str,
    counts: tuple[str, ...],
    records: str,
    harm: str,
    place: str,
    code: str,
) -> None:
    """A shop setting recorded money was written under cannot be relabelled."""
    count = _locked_record_count(store, *counts)
    if count:
        raise ConflictError(
            f"{setting} cannot change from {old} to {new}: {count} {records} "
            f"already exist and {harm}. Nothing was saved — keep {old}, "
            f"or start a new database for a shop {place}",
            code=code,
        )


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
    previous = shop_settings(store)
    if previous is not None:
        for setting, old, new, counts, records, harm, place, code in (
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
            (
                "timezone",
                str(previous["timezone"]),
                tz_name,
                (
                    "(SELECT COUNT(*) FROM reservations "
                    "WHERE status NOT IN ('cancelled', 'expired'))",
                ),
                "live booking/payment record(s)",
                f"their days and money were recorded in {previous['timezone']} shop time; "
                "changing it would move recorded money across month boundaries",
                "in another timezone",
                "timezone_locked",
            ),
            # Amounts are stored as bare cents in the shop currency; there
            # is no conversion. Once a booking is quoted or a rental exists
            # its quote or invoice was issued in the old currency, and
            # relabelling it at the same numbers would rewrite a document
            # the customer already holds. Money recorded without either
            # (a deposit paid on account) is held in the old currency too,
            # including instalment-plan money left on a cancelled booking.
            (
                "currency",
                str(previous["currency"]),
                currency,
                (
                    "(SELECT COUNT(*) FROM rentals)",
                    "(SELECT COUNT(*) FROM reservations WHERE status != 'cancelled')",
                ),
                "booking(s), rental(s) or payment(s)",
                f"their quotes and invoices were issued in {previous['currency']} at these "
                "amounts; changing the code would relabel them without converting anything",
                "trading in another currency",
                "currency_locked",
            ),
        ):
            if old != new:
                _refuse_locked_setting(
                    store,
                    setting=setting,
                    old=old,
                    new=new,
                    counts=counts,
                    records=records,
                    harm=harm,
                    place=place,
                    code=code,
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
                (int(previous["tax_percent"]), _now_text()),
            )
        conn.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, terms_days, "
            "updated_at) VALUES (1, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "name = excluded.name, timezone = excluded.timezone, currency = excluded.currency, "
            "tax_percent = excluded.tax_percent, terms_days = excluded.terms_days, "
            "updated_at = excluded.updated_at",
            (name, tz_name, currency, tax, terms, _now_text()),
        )
        store.audit(actor, "shop.setup", "shop", 1, f"{name} {currency} {tz_name}")
    saved = shop_settings(store)
    assert saved is not None
    return saved


def _add_field(fields: dict[str, str], name: str, value: str) -> None:
    # The booking form ticks one box per asset under one name; join
    # those, and only those, instead of keeping the last.
    if name == "asset_codes" and fields.get(name):
        fields[name] = f"{fields[name]},{value}"
    else:
        fields[name] = value


def _parse_form(headers: Form, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    content_type = headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        fields: dict[str, str] = {}
        for name, value in parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True):
            _add_field(fields, name, value)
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
            else:
                _add_field(form, params["name"], content.decode("utf-8", "replace"))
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


def _ticked(form: Form, field: str) -> bool:
    """Whether a checkbox-style form field was ticked, in any spelling."""
    return form.get(field, "").strip().lower() in {"true", "1", "yes", "on"}


def _customer_code(store: Store, reservation_id: int) -> str:
    """The customer a booking belongs to, for money recorded against it."""
    row = store.fetch_one(
        "SELECT c.code AS code FROM reservations r JOIN customers c "
        "ON c.id = r.customer_id WHERE r.id = ?",
        (reservation_id,),
    )
    if row is None:
        raise NotFoundError(f"reservation {reservation_id} does not exist")
    return str(row["code"])


def _html_page(title: str, body: str) -> str:
    """One standalone page: the plain answers and the invoice share it."""
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title></head><body>{body}</body></html>"
    )


def _import_outcome(kind: str, result: Mapping[str, Any]) -> tuple[int, str]:
    """How many rows an import created (or would), and what to call them."""
    created = int(result["imported"] if kind == "customers" else result["booked"])
    return created, "customer(s)" if kind == "customers" else "booking(s)"


def _customer_fields(
    form: Form, *, credit_default_cents: int | None = None
) -> tuple[str, str, int]:
    """The name, contact and credit limit both customer forms carry."""
    return (
        _required(form, "name", "customer name"),
        form.get("contact", ""),
        _money_field(form, "credit_limit", "credit limit", default_cents=credit_default_cents),
    )


def _now_text() -> str:
    """Now as the stored instant text every screen table records."""
    return format_instant(utc_now())


def _zone(settings: Mapping[str, Any]) -> ZoneInfo:
    """The shop timezone typed form times are read in."""
    return ZoneInfo(str(settings["timezone"]))


def _tax_percent(settings: Mapping[str, Any]) -> int:
    return int(settings["tax_percent"])


def _row_money(row: Mapping[str, Any], field: str, settings: Mapping[str, Any]) -> str:
    """A stored cents column as the screen shows it, currency included."""
    return _money(int(row[field]), settings)


def _customer_label(customer: Mapping[str, Any]) -> str:
    return f"Customer {customer['code']} ({customer['name']})"


def _code_name(form: Form, kind: str) -> tuple[str, str]:
    """The code and name the depot, category and asset forms all carry."""
    return _required(form, "code", f"{kind} code"), _required(form, "name", f"{kind} name")


def _is_read_error(error: KitwardError) -> bool:
    """A database that cannot be read, as opposed to a refused form."""
    return error.code in ("db_schema", "db_open") or error.code.endswith("_read_failed")


def _shop_time(settings: Mapping[str, Any] | None, value: Any) -> str:
    """A stored instant in shop time; no setup yet means no zone to read in."""
    return webui_pages.shop_time_text(value, str(settings["timezone"]) if settings else "")


def _require_confirmed(reservation_id: int, status: Any, action: str) -> None:
    """Only a confirmed booking can be checked out or moved."""
    if status != "confirmed":
        raise StateError(
            f"booking {reservation_id} is {status}; only a confirmed booking can be {action}",
            code="not_confirmed",
        )


def _difference_text(held: int, reference: int, settings: Mapping[str, Any], name: str) -> str:
    """How far a held deposit sits from the figure it is compared with."""
    if held < reference:
        return f"{_money(reference - held, settings)} short of {name}"
    return f"{_money(held - reference, settings)} more than {name}"


def _byte_count(result: Mapping[str, Any]) -> str:
    return f"({result['bytes']} bytes)"


def _window_text(form: Form) -> str:
    """The typed start and return days both booking forms report."""
    return f"{form['starts_on']} to {form['ends_on']}"


def _charge_field(form: Form, field: str) -> int:
    """A return charge left blank means no charge."""
    return _money_field(form, field, f"{field} charge", default_cents=0)


def _no_route() -> NotFoundError:
    return NotFoundError("that action does not exist", code="no_route")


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

    def _act(
        self, store: Store, service: Callable[..., _Result], *args: Any, **kwargs: Any
    ) -> _Result:
        """One screen write: the domain service, stamped with this actor.

        Every write the screen records — setup, registry, customer,
        booking, checkout, return, payment, import — goes to the same
        services the CLI calls, as ``(store, actor, ...)``; this is
        the one place that pairing is made, so no form can record
        money under a different actor, or against a different store
        than the one it read. A form with several writes binds the
        store once, ``act = partial(self._act, store)``.
        """
        return service(store, self.actor, *args, **kwargs)

    @contextlib.contextmanager
    def _open_store(self) -> Iterator[Store]:
        """The shop database with the screen's own tables in place.

        This is the one place a screen request ensures those tables;
        the actions it dispatches to read and write them without
        ensuring them again. The public helpers above keep ensuring
        for callers that hand them a store of their own.
        """
        with Store.open(self.db_path) as store:
            ensure_tables(store)
            yield store

    def _page(self, status: int, make: Callable[[Store], str]) -> tuple[int, str]:
        """One answer made from a freshly opened store.

        The day page, an invoice, a refused preview, an error page
        and the restore answer each open the shop database, make
        their page from it and close it again; that opening is this
        one place, so no answer can render from a store another
        request is still writing through. A form dispatch keeps its
        own opening: it writes through the store it renders from.
        """
        with self._open_store() as store:
            return status, make(store)

    def _unreadable(self, detail: str) -> tuple[int, str]:
        """A database that cannot be read is an error, never an empty shop."""
        return 500, self._plain(
            f"The database could not be read: {detail}. This is a "
            "read error, not an empty shop — restore a backup or "
            "repair the database file, then reload."
        )

    def _invoice(self, store: Store, settings: Mapping[str, Any], rental_id: int) -> dict[str, Any]:
        """A rental's invoice at the rate it was issued at, not today's."""
        return invoices.build_invoice(
            store,
            rental_id,
            tax_percent=rental_tax_percent(store, rental_id, _tax_percent(settings)),
            payment_terms_days=int(settings["terms_days"]),
        )

    def _freeze_tax(self, store: Store, settings: Mapping[str, Any], rental_id: int) -> None:
        """Pin a rental's invoice to the shop rate in force now."""
        freeze_rental_tax(store, rental_id, _tax_percent(settings))

    def _write_customer(
        self,
        write: Callable[..., dict[str, Any]],
        store: Store,
        code: str,
        name: str,
        contact: str,
        credit_limit: int,
    ) -> dict[str, Any]:
        """The customer write both the add and edit forms record."""
        return self._act(store, write, code, name, contact=contact, credit_limit_cents=credit_limit)

    def _refuse_plain(self, status: int, text: str) -> tuple[int, str]:
        return status, self._plain(text)

    def _record_rental_payment(
        self,
        store: Store,
        code: str,
        amount: int,
        rental_id: int,
        form: Form,
        *,
        kind: str = "payment",
        note: str | None = None,
    ) -> None:
        """Money recorded against a rental from its pay/correct forms."""
        self._act(
            store,
            ledger.record_payment,
            code,
            amount,
            kind=kind,
            rental_id=rental_id,
            method=form.get("method", ""),
            note=form.get("note", "") if note is None else note,
        )

    def _balance_due_text(self, store: Store, settings: Mapping[str, Any], rental_id: int) -> str:
        return (
            "balance due including tax now "
            f"{_money(self._due_cents(store, settings, rental_id), settings)}"
        )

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
                return self._unreadable(str(error))
            except KitwardError as error:
                if not _is_read_error(error):
                    raise
                return self._unreadable(error.message)

    def _handle(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes | str
    ) -> tuple[int, str]:
        clean = {str(k).lower(): str(v) for k, v in headers.items()}
        parsed_path = urlparse(path)
        route = parsed_path.path.rstrip("/") or "/"
        query: dict[str, str] = {}
        for name, value in parse_qsl(parsed_path.query, keep_blank_values=True):
            query.setdefault(name, value)
        form: Form | None = None
        raw = body.encode() if isinstance(body, str) else body
        if not _host_allowed(clean, method):
            return self._refuse_plain(403, "This page is only served to this computer.")
        if len(raw) > _MAX_BODY:
            return self._refuse_plain(413, "That upload is too large.")
        try:
            if method == "GET":
                return self._get(route, query)
            if method != "POST":
                return self._refuse_plain(405, "That method is not used here.")
            form, files = _parse_form(clean, raw)
            if not secrets.compare_digest(form.get("token", ""), self.token):
                return self._refuse_plain(403, "This form is stale; reload the page and retry.")
            if route == "/restore":
                return self._restore(form)
            with self._open_store() as store:
                message, preview = self._dispatch(store, route, form, files)
                return 200, self._render(store, message=message, preview=preview)
        except _PreviewRefused as refused:
            message, preview = refused.message, refused.preview
            return self._page(
                200, lambda store: self._render(store, error=message, preview=preview)
            )
        except KitwardError as error:
            if _is_read_error(error):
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
                {
                    "asset_values": form if route == "/asset" else None,
                    "booking_values": form if route == "/booking" else None,
                    "customer_values": customer_values,
                },
            )

    def _plain(self, text: str) -> str:
        return _html_page("Kitward", f"<p>{html.escape(text)}</p>")

    def _render(
        self,
        store: Store,
        *,
        message: str = "",
        error: str = "",
        preview: dict[str, Any] | None = None,
        values: Mapping[str, Form | None] | None = None,
    ) -> str:
        kept = values or {}
        return webui_pages.render_day(
            store,
            token=self.token,
            message=message,
            error=error,
            preview=preview,
            asset_values=kept.get("asset_values"),
            booking_values=kept.get("booking_values"),
            customer_values=kept.get("customer_values"),
        )

    def _error_page(
        self, error: KitwardError, values: Mapping[str, Form | None] | None = None
    ) -> tuple[int, str]:
        status = {
            NotFoundError: 404,
            ConflictError: 409,
            StateError: 409,
            EnvironmentError_: 500,
        }.get(type(error), 400)
        try:
            return self._page(
                status, lambda store: self._render(store, error=error.message, values=values)
            )
        except (KitwardError, sqlite3.Error):
            return status, self._plain(error.message)

    def _get(self, route: str, query: Mapping[str, str]) -> tuple[int, str]:
        match = _RESERVATION.match(route)
        if route == "/":
            return self._page(200, lambda store: self._render(store))
        if route == "/trend":
            # Read-only: one page over the trend report functions,
            # metric and scope chosen from dropdowns.
            with self._open_store() as store:
                return webui_trend.render_trend_page(
                    store, actor=self.actor, settings=shop_settings(store), query=query
                )
        if match and match.group(2) == "invoice":
            reservation_id = int(match.group(1))
            return self._page(200, lambda store: self._invoice_page(store, reservation_id))
        return self._page(404, lambda store: self._render(store, error="That page does not exist."))

    def _settings_or_refuse(self, store: Store) -> dict[str, Any]:
        settings = shop_settings(store)
        if settings is None:
            raise StateError(
                "set up the shop first (step 1): name, timezone, currency, "
                "tax percent and payment terms are all needed before trading",
                code="shop_not_setup",
            )
        return settings

    def _add_place(
        self, store: Store, form: Form, kind: str, add: Callable[..., dict[str, Any]], *extra: str
    ) -> str:
        """The depot and category forms: a code, a name, and what was added."""
        code, name = _code_name(form, kind.lower())
        place = self._act(store, add, code, name, *extra)
        return f"{kind} {place['code']} ({place['name']}) added."

    def _dispatch(
        self, store: Store, route: str, form: Form, files: Files
    ) -> tuple[str, dict[str, Any] | None]:
        if route == "/setup":
            saved = self._act(store, _save_settings, form)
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
        return self._trading_action(store, settings, route, form), None

    def _trading_action(
        self, store: Store, settings: Mapping[str, Any], route: str, form: Form
    ) -> str:
        """The depot, category, asset, customer and booking forms."""
        if route == "/depot":
            return self._add_place(
                store, form, "Depot", registry_places.add_depot, form.get("address", "")
            )
        if route == "/category":
            return self._add_place(store, form, "Category", registry_places.add_category)
        if route == "/asset":
            code, name = _code_name(form, "asset")
            asset = self._act(
                store,
                registry.add_asset,
                code,
                name,
                _required(form, "category_code", "category"),
                _required(form, "depot_code", "depot"),
                _money_field(form, "daily_rate", "daily rate"),
                _money_field(form, "deposit", "deposit"),
                _money_field(form, "replacement", "replacement value"),
                serial=form.get("serial", ""),
            )
            return (
                f"Asset {asset['code']} ({asset['name']}) added at {asset['depot_code']}, "
                f"daily rate {_row_money(asset, 'daily_rate_cents', settings)}."
            )
        if route == "/customer":
            with store.transaction():
                code = _required(form, "code", "customer code")
                name, contact, credit_limit = _customer_fields(form, credit_default_cents=0)
                customer = self._write_customer(
                    customers.add_customer, store, code, name, contact, credit_limit
                )
                if form.get("blocked") == "true":
                    customer = self._act(
                        store, customers.set_customer_blocked, str(customer["code"]), True
                    )
            limit = int(customer["credit_limit_cents"])
            credit = (
                f"credit limit {_money(limit, settings)}" if limit else "no credit (limit 0.00)"
            )
            blocked = ", blocked" if customer["blocked"] else ""
            return f"{_customer_label(customer)} added, {credit}{blocked}."
        if route == "/booking":
            return self._create_booking(store, settings, form)
        if match := _CUSTOMER.match(route):
            return self._customer_action(store, settings, match.group(1), match.group(2), form)
        raise _no_route()

    def _customer_action(
        self, store: Store, settings: Mapping[str, Any], code: str, action: str, form: Form
    ) -> str:
        def write() -> dict[str, Any]:
            if action == "edit":
                name, contact, credit_limit = _customer_fields(form)
                return self._write_customer(
                    customers.update_customer, store, code, name, contact, credit_limit
                )
            return self._act(store, customers.set_customer_blocked, code, action == "block")

        # A customer row that cannot be read is an error, never an
        # empty customer list or a silent no-op.
        customer = webui_pages.read_or_refuse(
            write,
            f"customer {code} could not be read or saved ({{error}}); "
            "nothing was changed — this is not an empty shop",
            "customer_read_failed",
        )
        if action == "edit":
            state = "blocked" if customer["blocked"] else "active"
            return (
                f"{_customer_label(customer)} saved: "
                f"credit limit {_row_money(customer, 'credit_limit_cents', settings)}, "
                f"{state}."
            )
        tail = (
            "blocked: new bookings and checkouts are refused; history is untouched."
            if action == "block"
            else "unblocked: new bookings and checkouts are allowed again."
        )
        return f"{_customer_label(customer)} {tail}"

    def _create_booking(self, store: Store, settings: Mapping[str, Any], form: Form) -> str:
        starts_at, ends_at, days = _day_window(form, _zone(settings))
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
        act = partial(self._act, store)
        with store.transaction():
            created = act(
                bookings.create_reservation,
                _required(form, "customer_code", "customer"),
                starts_at,
                ends_at,
                asset_codes=codes,
                quoted_days=days,
                note=form.get("note", ""),
            )
            confirmed = act(booking_lifecycle.confirm_reservation, int(created["id"]))
        return (
            f"Booking {confirmed['id']} confirmed for {confirmed['customer_code']} "
            f"({', '.join(codes)}): {_window_text(form)} "
            f"shop time, {settings['timezone']}, {days} charged day(s), quoted "
            f"{_row_money(confirmed, 'quoted_cents', settings)}, deposit "
            f"{_row_money(confirmed, 'deposit_cents', settings)}."
        )

    def _reservation_action(
        self,
        store: Store,
        settings: Mapping[str, Any],
        reservation_id: int,
        action: str,
        form: Form,
    ) -> str:
        zone = _zone(settings)
        act = partial(self._act, store)
        if action == "cancel":
            act(booking_lifecycle.cancel_reservation, reservation_id)
            return f"Booking {reservation_id} cancelled; its assets are free again."
        if action == "modify":
            return self._modify(store, settings, reservation_id, form)
        if action == "checkout":
            row = store.fetch_one(
                "SELECT status, deposit_cents FROM reservations WHERE id = ?", (reservation_id,)
            )
            if row is None:
                raise NotFoundError(f"reservation {reservation_id} does not exist")
            _require_confirmed(reservation_id, row["status"], "checked out")
            booking_deposit = int(row["deposit_cents"])
            # The counter figure is compared with what is still due
            # at the counter, not the whole agreed deposit: money
            # paid on account in instalments is already held.
            position = deposit_balance.checkout_deposit_position(store, reservation_id)
            counter_due = int(position["counter_due_cents"])
            held = _money_field(form, "deposit_held", "deposit held", default_cents=counter_due)
            confirmed = _ticked(form, "deposit_differs_ok")
            if held != counter_due and not confirmed:
                # A dropped digit here leaves the shop under-secured
                # with nothing on screen saying so; name the difference
                # and make the clerk confirm it is deliberate.
                due_name = (
                    "the deposit still due at the counter"
                    if int(position["paid_on_account_cents"])
                    else "the booking deposit"
                )
                gap = _difference_text(held, counter_due, settings, due_name)
                raise ConflictError(
                    f"deposit held {_money(held, settings)} is {gap} of "
                    f"{_money(counter_due, settings)} on booking "
                    f"{reservation_id}; nothing was checked out — correct the "
                    'amount, or tick "Deposit held differs from the booking '
                    'deposit" on the check-out form to record the difference '
                    "deliberately",
                    code="deposit_differs",
                )
            rental = act(
                rentals.checkout,
                reservation_id,
                _moment(form, "checked out at", zone),
                held,
                deposit_excess_ok=confirmed,
                pickup_name=form.get("pickup_name", "").strip() or None,
                pickup_timezone=str(settings["timezone"]) or None,
                deposit_method=form.get("deposit_method", "").strip(),
            )
            self._freeze_tax(store, settings, int(rental["id"]))
            note = ""
            total_held = int(rental["deposit_held_cents"])
            # Against the agreed deposit: a negotiated instalment
            # plan total replaces the booking snapshot, so a plan
            # paid in full flags no shortfall.
            agreed_deposit = int(position["agreed_cents"])
            deposit_name = (
                "agreed deposit" if agreed_deposit != booking_deposit else "booking deposit"
            )
            if total_held != agreed_deposit:
                compared = f"the {_money(agreed_deposit, settings)} {deposit_name}"
                note = (
                    f" That is {_difference_text(total_held, agreed_deposit, settings, compared)}"
                )
                note += (
                    "; the shortfall stays flagged on the booking until the deposit is refunded."
                    if total_held < agreed_deposit
                    else "."
                )
            return (
                f"Checked out: rental {rental['id']} for booking {reservation_id}, deposit "
                f"held {_row_money(rental, 'deposit_held_cents', settings)}.{note}"
            )
        rental_id = self._rental_for(store, reservation_id, form)
        required = {
            "return": ("out", f"rental {rental_id} is not out; it cannot be returned", "not_out"),
            "refund-deposit": (
                "returned",
                "the deposit is refunded only after the rental is returned",
                "not_returned",
            ),
        }.get(action)
        if required is not None:
            self._require_rental_status(store, rental_id, *required)
        if action == "return":
            returned = act(
                rentals.return_rental,
                rental_id,
                _moment(form, "returned at", zone),
                damage_cents=_charge_field(form, "damage"),
                cleaning_cents=_charge_field(form, "cleaning"),
                note=form.get("note", ""),
            )
            # The invoice is issued on return; pin its tax rate even
            # when the checkout happened outside this screen.
            self._freeze_tax(store, settings, rental_id)
            extra = sum(int(c["amount_cents"]) for c in returned["charges_added"])
            return f"Rental {rental_id} returned" + (
                f" with {_money(extra, settings)} of extra charges."
                if extra
                else " with no extra charges."
            )
        if action in ("pay", "correct-payment"):
            return self._pay_or_correct(
                store,
                settings,
                reservation_id,
                rental_id,
                form,
                correction=action == "correct-payment",
            )
        if action == "refund-deposit":
            # Still refundable, not merely held less marker refunds:
            # deposit kept against the balance is already spent.
            remaining = int(ledger.rental_statement(store, rental_id)["deposit_remaining_cents"])
            amount = _money_field(form, "amount", "refund amount", default_cents=remaining)
            refund = act(ledger.refund_deposit, rental_id, amount, method=form.get("method", ""))
            return (
                f"Deposit refund of {_money(amount, settings)} recorded; "
                f"{_row_money(refund, 'deposit_remaining_cents', settings)} of the "
                "deposit remains held."
            )
        raise _no_route()

    def _rental_row(self, store: Store, rental_id: int) -> dict[str, Any] | None:
        """The rental state the return and refund forms both check."""
        return store.fetch_one(
            "SELECT status, deposit_held_cents FROM rentals WHERE id = ?", (rental_id,)
        )

    def _require_rental_status(
        self, store: Store, rental_id: int, status: str, message: str, code: str
    ) -> None:
        """Only a rental in the named state takes the form's action."""
        row = self._rental_row(store, rental_id)
        if row is None or row["status"] != status:
            raise StateError(message, code=code)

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
        _require_confirmed(reservation_id, old["status"], "moved")
        starts_at, ends_at, days = _day_window(form, _zone(settings))
        # The move is a correction of the booked document, so it is
        # priced on the booked terms (snapshotted rates, deposit and
        # pricing rule), never on today's catalogue; one transaction,
        # so a clash rolls the whole move back.
        confirmed = self._act(
            store, bookings.move_reservation, reservation_id, starts_at, ends_at, quoted_days=days
        )
        return (
            f"Booking {reservation_id} moved to booking {confirmed['id']}: "
            f"{_window_text(form)}, quoted "
            f"{_row_money(confirmed, 'quoted_cents', settings)}."
        )

    def _due_cents(self, store: Store, settings: Mapping[str, Any], rental_id: int) -> int:
        """What this rental's invoice still asks for, tax included.

        Taxed at the rate the invoice was issued at, not today's shop
        rate: a later rate change must not move a balance already
        quoted or partly paid.
        """
        return int(self._invoice(store, settings, rental_id)["balance_due_cents"])

    def _pay_or_correct(
        self,
        store: Store,
        settings: Mapping[str, Any],
        reservation_id: int,
        rental_id: int,
        form: Form,
        *,
        correction: bool,
    ) -> str:
        """Record a payment, or undo one recorded by mistake in whole or part.

        A payment is capped at the balance due including tax; a
        correction is capped at what was recorded as paid, and any
        deposit it releases becomes refundable again.
        """
        code = _customer_code(store, reservation_id)
        applied_before = 0
        if correction:
            statement = ledger.rental_statement(store, rental_id)
            limit = int(statement["payments_cents"])
            applied_before = int(statement["deposit_applied_cents"])
            if limit <= 0:
                raise StateError(
                    f"no payment is recorded on this booking for {code}; "
                    "there is nothing to correct",
                    code="nothing_paid",
                )
        else:
            # Money changing hands settles the invoice at today's rate if
            # it was never pinned (checkout outside this screen).
            self._freeze_tax(store, settings, rental_id)
            limit = self._due_cents(store, settings, rental_id)
            if limit <= 0:
                raise StateError(
                    f"customer {code} owes nothing on this booking, tax "
                    "included; there is no balance to pay",
                    code="nothing_owed",
                )
        label = "correction amount" if correction else "payment amount"
        amount = _money_field(form, "amount", label, default_cents=None if correction else limit)
        if amount > limit:
            # An extra digit must not become a recorded overpayment the
            # screen cannot undo; name the excess and record nothing.
            if correction:
                head = (
                    f"correction of {_money(amount, settings)} is more than the "
                    f"{_money(limit, settings)} recorded as paid on this booking"
                )
                tail, code = "", "correction_exceeds_paid"
            else:
                head = (
                    f"payment of {_money(amount, settings)} is "
                    f"{_money(amount - limit, settings)} more than the "
                    f"{_money(limit, settings)} balance due including tax on this booking"
                )
                tail, code = ", or check the amount for an extra digit", "overpayment"
            raise ConflictError(
                f"{head}; nothing was recorded — enter {_money(limit, settings)} or less{tail}",
                code=code,
            )
        if correction:
            self._record_rental_payment(
                store, code, amount, rental_id, form, kind="refund", note="payment correction"
            )
        else:
            self._record_rental_payment(store, code, amount, rental_id, form)
        note = ""
        if correction:
            released = applied_before - int(
                ledger.rental_statement(store, rental_id)["deposit_applied_cents"]
            )
            if released > 0:
                note = (
                    f" {_money(released, settings)} of deposit kept against the "
                    "balance is refundable again."
                )
        recorded = "Payment correction" if correction else "Payment"
        return (
            f"{recorded} of {_money(amount, settings)} recorded for {code}; "
            f"{self._balance_due_text(store, settings, rental_id)}.{note}"
        )

    def _invoice_page(self, store: Store, reservation_id: int) -> str:
        settings = self._settings_or_refuse(store)
        rental_id = self._rental_for(store, reservation_id, {})
        invoice = self._invoice(store, settings, rental_id)
        esc, customer = html.escape, invoice["customer"]
        issued = _shop_time(settings, invoice["issued_at"])
        due = _shop_time(settings, invoice["due_date"])
        lines = "".join(
            f"<tr><td>{esc(str(line['label']))}</td><td>{line['count']}</td>"
            f"<td>{_row_money(line, 'amount_cents', settings)}</td></tr>"
            for line in invoice["lines"]
        )
        totals = "".join(
            f"{label} {_row_money(invoice, field, settings)}<br>"
            for label, field in (
                ("Subtotal", "subtotal_cents"),
                (f"Tax {invoice['tax_percent']}%:", "tax_cents"),
                ("Total", "total_cents"),
                ("Paid", "payments_applied_cents"),
            )
        )
        return _html_page(
            f"Invoice {invoice['invoice_number']}",
            f"<h1>{esc(str(settings['name']))}</h1><h2>Invoice {esc(invoice['invoice_number'])}"
            f"</h2><p>Customer: {esc(str(customer['code']))} ({esc(str(customer['name']))})"
            f"<br>Issued: {esc(issued)}<br>Due: {esc(due)} "
            f"({invoice['payment_terms_days']} days)</p>"
            f"<table><tr><th>Charge</th><th>Count</th><th>Amount</th></tr>{lines}</table>"
            f"<p>{totals}"
            f"<strong>Balance due {_row_money(invoice, 'balance_due_cents', settings)}"
            '</strong></p><p><a href="/">Back to the rental day</a></p>',
        )

    def _import_preview(
        self, store: Store, kind: str, form: Form, files: Files
    ) -> tuple[str, dict[str, Any]]:
        filename, raw = files.get("file", ("", b""))
        if not filename or not raw:
            raise ValidationError("choose a CSV file to preview", code="missing_file")
        encoding = _required(form, "encoding", "file encoding").lower()
        if encoding not in _ENCODINGS:
            raise _bad_encoding("file encoding must be utf-8 or windows-1256")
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
                raise _bad_encoding(
                    f"this file looks like {label} text; re-save it as UTF-8 and preview it again"
                )
        try:
            text = raw.decode(encoding)  # strict: never replace characters
        except UnicodeDecodeError:
            other = "windows-1256" if encoding == "utf-8" else "utf-8"
            raise _bad_encoding(
                f"this file is not valid {encoding} text; if it was saved "
                f"as {other}, choose {other} and preview again"
            ) from None
        date_format = (
            _required(form, "date_format", "date format in the file")
            if kind == "bookings"
            else None
        )
        digest = hashlib.sha256(raw).hexdigest()
        self._refuse_imported(store, digest)
        result = self._run_import(store, kind, text, date_format, dry_run=True)
        created, noun = _import_outcome(kind, result)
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
        created, noun = _import_outcome(kind, result)
        del self._previews[(self.token, kind)]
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
                    _now_text(),
                ),
            )
        detail = "".join(f" Row {e['row']}: {e['message']}" for e in result["errors"][:5])
        return (
            f"Imported {created} {noun} from {staged['filename']}; "
            f"{len(result['errors'])} row(s) skipped.{detail}"
        )

    def _refuse_imported(self, store: Store, digest: str) -> None:
        row = store.fetch_one(
            "SELECT kind, reference, imported_at FROM import_files WHERE sha256 = ?", (digest,)
        )
        if row is not None:
            imported_at = _shop_time(shop_settings(store), row["imported_at"])
            raise ConflictError(
                f"this exact file was already imported as {row['kind']} "
                f"({row['reference']}) at {imported_at}; it will not "
                "be imported twice",
                code="already_imported",
            )

    def _run_import(
        self, store: Store, kind: str, text: str, date_format: str | None, *, dry_run: bool
    ) -> dict[str, Any]:
        act = partial(self._act, store)
        if kind == "customers":
            rows = importing.parse_import_rows(text, "csv")
            return act(
                importing.import_records,
                "customers",
                [record for _n, record in rows],
                row_numbers=[n for n, _r in rows],
                dry_run=dry_run,
            )
        return act(
            bookings_import.import_bookings_csv, text, date_format=date_format, dry_run=dry_run
        )

    def _backup(self, store: Store, form: Form) -> str:
        destination = _required(form, "destination", "backup file path")
        result = backup.backup_database(store, destination, overwrite=False)
        return (
            f"Backed up to {result['path']} {_byte_count(result)}, "
            "shop setup and import history included."
        )

    def _restore(self, form: Form) -> tuple[int, str]:
        source = _required(form, "source", "backup file to restore from")
        destination = _required(form, "destination", "restore to file path")
        overwrite = _ticked(form, "overwrite")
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
        note = (
            "This is now the live database, shop setup included."
            if live
            else "The live database was not changed; restart Kitward with "
            f"--db {destination} to work in the restored file."
        )
        message = f"Restored {source} to {result['path']} {_byte_count(result)}. {note}"
        return self._page(200, lambda store: self._render(store, message=message))


def serve(db_path: str | Path, port: int = 8767, actor: str = "counter") -> int:
    if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
        raise ValidationError("port must be between 0 and 65535", code="bad_port")
    app = WebApp(db_path, actor=actor)

    class Handler(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            status, page = app.handle(self.command, self.path, dict(self.headers), body)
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

        # GET and POST are answered the same way; the app decides.
        do_GET = _answer
        do_POST = _answer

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
