"""The screen, driven the way a browser drives it: forms off the page.

Every test talks to ``WebApp.handle`` with the host the screen serves
on, reads the form it is about to submit out of the rendered page
(token and hidden fields included), and posts it back. The full day
mirrors the README working day on screen; the mistake tests cover the
ordinary files and requests a clerk actually produces: a file in the
wrong encoding, the same file applied twice, an empty cell, a foreign
origin, a file where every row is wrong, and a semicolon export.
"""

from __future__ import annotations

import re
import sqlite3
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from kitward.webui import WebApp

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1:8767"
ORIGIN = f"http://{HOST}"


class Reply:
    """One handle() answer, normalised to status, headers and text."""

    def __init__(self, result: Any) -> None:
        status: Any = 200
        headers: Any = {}
        body: Any = result
        if isinstance(result, (tuple, list)):
            status = result[0] if result else 200
            body = result[-1] if len(result) > 1 else ""
            headers = result[1] if len(result) > 2 else {}
        elif not isinstance(result, (str, bytes)):
            status = getattr(result, "status", getattr(result, "status_code", 200))
            headers = getattr(result, "headers", {})
            body = getattr(result, "body", getattr(result, "text", ""))
            if callable(body):
                body = body()
        self.status = int(status)
        self.headers = headers
        if isinstance(body, bytes):
            self.text = body.decode("utf-8", errors="replace")
        else:
            self.text = "" if body is None else str(body)

    def __repr__(self) -> str:  # pragma: no cover - failure messages only
        return f"Reply({self.status}, {self.text[:400]!r})"


class _Forms(HTMLParser):
    """Collect POST forms and their default field values from a page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.forms: list[dict[str, Any]] = []
        self._form: dict[str, Any] | None = None
        self._select: str | None = None
        self._select_value: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._form = {"action": values.get("action", ""), "fields": {}}
            self.forms.append(self._form)
        elif self._form is None:
            return
        elif tag == "input":
            kind = values.get("type", "text").lower()
            name = values.get("name", "")
            if not name or kind in ("submit", "button", "file", "image"):
                return
            if kind in ("checkbox", "radio") and "checked" not in values:
                return
            self._form["fields"][name] = values.get("value", "")
        elif tag == "select":
            self._select = values.get("name", "")
            self._select_value = None
        elif (
            tag == "option"
            and self._select
            and (self._select_value is None or "selected" in values)
        ):
            self._select_value = values.get("value", "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "form":
            self._form = None
        elif tag == "select" and self._form is not None and self._select:
            self._form["fields"][self._select] = self._select_value or ""
            self._select = None
            self._select_value = None


def form_fields(page: str, action: str) -> dict[str, str]:
    """The default fields of the form posting to ``action`` on a page."""
    parser = _Forms()
    parser.feed(page)
    for form in parser.forms:
        if form["action"] == action:
            return dict(form["fields"])
    raise AssertionError(f"no form posting to {action} on the page")


class Screen:
    """A WebApp plus the small browser habits the tests need."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.app = WebApp(str(db_path))

    def request(
        self,
        method: str,
        path: str,
        body: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> Reply:
        sent = {"host": HOST, **(headers or {})}
        return Reply(self.app.handle(method, path, sent, body))

    def get(self, path: str = "/") -> Reply:
        reply = self.request("GET", path)
        assert reply.status == 200, reply
        return reply

    def submit(
        self,
        action: str,
        fields: dict[str, str],
        *,
        files: dict[str, tuple[str, bytes]] | None = None,
        origin: str = ORIGIN,
    ) -> Reply:
        if files:
            boundary = "----kitward-screen-test"
            chunks: list[bytes] = []
            for name, value in fields.items():
                chunks.append(
                    f"--{boundary}\r\nContent-Disposition: form-data; "
                    f'name="{name}"\r\n\r\n{value}\r\n'.encode()
                )
            for name, (filename, data) in files.items():
                chunks.append(
                    f"--{boundary}\r\nContent-Disposition: form-data; "
                    f'name="{name}"; filename="{filename}"\r\n'
                    "Content-Type: text/csv\r\n\r\n".encode()
                    + data
                    + b"\r\n"
                )
            chunks.append(f"--{boundary}--\r\n".encode())
            body = b"".join(chunks)
            content_type = f"multipart/form-data; boundary={boundary}"
        else:
            body = urlencode(fields).encode()
            content_type = "application/x-www-form-urlencoded"
        headers = {
            "content-type": content_type,
            "content-length": str(len(body)),
            "origin": origin,
        }
        return self.request("POST", action, body, headers)

    def post(
        self,
        action: str,
        values: dict[str, str] | None = None,
        *,
        page: str | None = None,
        files: dict[str, tuple[str, bytes]] | None = None,
        origin: str = ORIGIN,
        drop: tuple[str, ...] = (),
    ) -> Reply:
        """Fill the form for ``action`` as rendered, then submit it."""
        fields = form_fields(page if page is not None else self.get().text, action)
        fields.update(values or {})
        for name in drop:
            fields.pop(name, None)
        return self.submit(action, fields, files=files, origin=origin)

    def preview(
        self,
        kind: str,
        data: bytes,
        *,
        filename: str,
        encoding: str = "utf-8",
        date_format: str | None = None,
    ) -> Reply:
        values = {"encoding": encoding}
        if date_format is not None:
            values["date_format"] = date_format
        return self.post(f"/import/{kind}/preview", values, files={"file": (filename, data)})

    def apply(self, kind: str, preview: Reply) -> tuple[Reply, dict[str, str]]:
        """Apply a preview; also return the fields, to try them again."""
        action = f"/import/{kind}/apply"
        fields = form_fields(preview.text, action)
        return self.submit(action, fields), fields


def assert_ok(reply: Reply) -> Reply:
    assert 200 <= reply.status < 400, reply
    return reply


def assert_refused(reply: Reply) -> Reply:
    assert reply.status >= 400, reply
    return reply


def rows(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def count(db_path: Path, table: str) -> int:
    return int(rows(db_path, f"SELECT COUNT(*) FROM {table}")[0][0])  # noqa: S608


def make_screen(tmp_path: Path, *, setup: bool = True) -> Screen:
    screen = Screen(tmp_path / "kitward.db")
    if setup:
        assert_ok(
            screen.post(
                "/setup",
                {
                    "name": "Harbor Hire",
                    "timezone": "Africa/Cairo",
                    "currency": "EGP",
                    "tax_percent": "0",
                    "terms_days": "14",
                },
            )
        )
    return screen


def add_registry(screen: Screen) -> None:
    """Depot MAIN, category TOOLS, drill at 25.00 a day, 100.00 deposit."""
    assert_ok(screen.post("/depot", {"code": "MAIN", "name": "Main depot"}))
    assert_ok(screen.post("/category", {"code": "TOOLS", "name": "Power tools"}))
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "DRILL-1",
                "name": "Rotary drill",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "25.00",
                "deposit": "100.00",
                "replacement": "450.00",
            },
        )
    )


def import_customers(screen: Screen, data: bytes, filename: str = "customers.csv") -> Reply:
    preview = assert_ok(screen.preview("customers", data, filename=filename))
    applied, _fields = screen.apply("customers", preview)
    return assert_ok(applied)


GOOD_CUSTOMER = (
    b"code,name,contact,credit_limit\nCUST-1,Harbor Build Ltd,ops@harborbuild.example,300.00\n"
)


def test_full_day_on_screen(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")
    home = screen.get()
    assert screen.app.token
    assert screen.app.token in home.text

    # Setup is explicit: the shop's own name, timezone, currency, tax
    # percent and payment terms, typed in rather than assumed.
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "0",
                "terms_days": "14",
            },
        )
    )
    home = screen.get()
    for shown in ("Harbor Hire", "Africa/Cairo", "EGP"):
        assert shown in home.text

    add_registry(screen)
    home = screen.get()
    assert "MAIN" in home.text
    assert "TOOLS" in home.text
    assert rows(
        screen.db_path,
        "SELECT code, daily_rate_cents, deposit_cents FROM assets",
    ) == [("DRILL-1", 2500, 10000)]

    # The faulty customers file: preview names the duplicate row and
    # the row with no name, and imports nothing until applied.
    customers = (ROOT / "examples" / "workday" / "customers.csv").read_bytes()
    preview = assert_ok(screen.preview("customers", customers, filename="customers.csv"))
    assert ">4<" in preview.text
    assert "duplicate" in preview.text.lower()
    assert ">5<" in preview.text
    assert "name" in preview.text.lower()
    assert count(screen.db_path, "customers") == 0
    applied, _fields = screen.apply("customers", preview)
    assert_ok(applied)
    assert count(screen.db_path, "customers") == 2

    # The faulty bookings file, dates declared day/month/year: the
    # repeat and the asset the shop does not own are named by row.
    bookings = (ROOT / "examples" / "workday" / "bookings.csv").read_bytes()
    preview = assert_ok(
        screen.preview("bookings", bookings, filename="bookings.csv", date_format="%d/%m/%Y")
    )
    assert ">3<" in preview.text
    assert ">4<" in preview.text
    assert "SAW-9" in preview.text
    assert count(screen.db_path, "reservations") == 0
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    booked = rows(
        screen.db_path,
        "SELECT id, status, quoted_cents, deposit_cents FROM reservations",
    )
    assert len(booked) == 1
    reservation_id, status, quoted, deposit = booked[0]
    assert status == "confirmed"
    assert (quoted, deposit) == (5000, 10000)

    # The booking carries its own actions, cancel and move included.
    home = screen.get()
    base = f"/reservations/{reservation_id}"
    for action in ("checkout", "cancel", "modify"):
        assert f'action="{base}/{action}"' in home.text

    # Checkout holds the 100.00 deposit; the return on the 29th is on
    # time, so the invoice is the hand arithmetic: 2 days at 25.00.
    assert_ok(
        screen.post(
            f"{base}/checkout",
            {"deposit_held": "100.00", "at": "2027-12-27T09:00"},
        )
    )
    assert rows(screen.db_path, "SELECT deposit_held_cents FROM rentals") == [(10000,)]
    assert_ok(
        screen.post(
            f"{base}/return",
            {"at": "2027-12-29T09:00", "damage": "0.00", "cleaning": "0.00"},
        )
    )
    assert rows(screen.db_path, "SELECT SUM(amount_cents) FROM charges") == [(5000,)]
    home = screen.get()
    assert "total 50.00" in home.text
    invoice_link = re.search(rf'href="({base}/invoice)"', home.text)
    if invoice_link is not None:
        assert "50.00" in screen.get(invoice_link.group(1)).text

    # Pay the 50.00, refund the 100.00 deposit: balances close at zero.
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "100.00", "method": "cash"}))
    payments = rows(
        screen.db_path,
        "SELECT kind, SUM(amount_cents) FROM payments GROUP BY kind ORDER BY kind",
    )
    assert ("payment", 5000) in payments
    assert sum(amount for _kind, amount in payments) >= 15000
    home = screen.get()
    assert "CUST-1" in home.text
    assert "0.00 EGP" in home.text

    # Backup, then restore it to a new file and check what came back.
    backup = tmp_path / "kitward-backup.db"
    assert_ok(screen.post("/backup", {"destination": str(backup)}))
    assert backup.exists() and backup.stat().st_size > 0
    restored = tmp_path / "kitward-restored.db"
    assert_ok(
        screen.post(
            "/restore",
            {"source": str(backup), "destination": str(restored), "overwrite": "true"},
        )
    )
    assert restored.exists() and restored.stat().st_size > 0
    assert count(restored, "customers") == 2
    assert count(restored, "reservations") == 1
    assert rows(restored, "SELECT SUM(amount_cents) FROM charges") == [(5000,)]


def test_cp1256_file_declared_utf8_is_refused_by_name(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    arabic_name = "شركة الأفق"
    text = f"code,name,contact,credit_limit\nCUST-9,{arabic_name},ops@example.com,300.00\n"
    data = text.encode("cp1256")

    refused = screen.preview("customers", data, filename="arabic-customers.csv", encoding="utf-8")
    assert refused.status >= 400 or "utf-8" in refused.text.lower(), refused
    assert "utf-8" in refused.text.lower(), refused
    assert count(screen.db_path, "customers") == 0

    # Declared as what it is, the same file previews with the Arabic
    # name readable, and applies.
    preview = assert_ok(
        screen.preview("customers", data, filename="arabic-customers.csv", encoding="windows-1256")
    )
    assert arabic_name in preview.text
    applied, _fields = screen.apply("customers", preview)
    assert_ok(applied)
    assert rows(screen.db_path, "SELECT code, name FROM customers") == [("CUST-9", arabic_name)]


def test_same_file_applied_twice_is_refused(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    preview = assert_ok(screen.preview("customers", GOOD_CUSTOMER, filename="c.csv"))
    applied, fields = screen.apply("customers", preview)
    assert_ok(applied)
    assert count(screen.db_path, "customers") == 1

    # The preview reference is spent: submitting the same apply again
    # is refused and creates nobody twice.
    again = screen.submit("/import/customers/apply", fields)
    assert again.status >= 400 or "already" in again.text.lower(), again
    assert count(screen.db_path, "customers") == 1


def test_empty_cell_is_a_row_error(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    bookings = (
        b"customer_code,asset_code,starts_on,ends_on\n"
        b"CUST-1,DRILL-1,27/12/2027,29/12/2027\n"
        b"CUST-1,,27/12/2027,29/12/2027\n"
    )
    preview = assert_ok(
        screen.preview("bookings", bookings, filename="bookings.csv", date_format="%d/%m/%Y")
    )
    assert ">3<" in preview.text
    assert "asset_code" in preview.text
    assert count(screen.db_path, "reservations") == 0
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    assert count(screen.db_path, "reservations") == 1


def test_foreign_origin_and_missing_token_are_403(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    values = {"code": "MAIN", "name": "Main depot"}

    foreign = screen.post("/depot", values, origin="https://example.com")
    assert foreign.status == 403, foreign
    assert count(screen.db_path, "depots") == 0

    tokenless = screen.post("/depot", values, drop=("token",))
    assert tokenless.status == 403, tokenless
    assert count(screen.db_path, "depots") == 0

    # The same form, from the screen itself with its token, works.
    assert_ok(screen.post("/depot", values))
    assert count(screen.db_path, "depots") == 1


def test_all_wrong_file_applies_nothing_and_offers_no_apply(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    data = (
        b"code,name,contact,credit_limit\n"
        b"CUST-1,,ops@harborbuild.example,300.00\n"
        b"CUST-2,,marta.ellison@example.com,300.00\n"
    )
    preview = screen.preview("customers", data, filename="customers.csv")
    assert 'action="/import/customers/apply"' not in preview.text, preview
    assert count(screen.db_path, "customers") == 0

    # And there is no apply to sneak past the preview with.
    fields = {"token": screen.app.token}
    assert_refused(screen.submit("/import/customers/apply", fields))
    assert count(screen.db_path, "customers") == 0


def test_semicolon_file_previews_and_applies(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    data = b"code;name;contact;credit_limit\nCUST-7;Semicolon Hire;hire@example.com;300.00\n"
    preview = assert_ok(screen.preview("customers", data, filename="customers.csv"))
    assert "CUST-7" in preview.text
    assert "Semicolon Hire" in preview.text
    applied, _fields = screen.apply("customers", preview)
    assert_ok(applied)
    assert rows(screen.db_path, "SELECT code, name FROM customers") == [
        ("CUST-7", "Semicolon Hire")
    ]


def test_setup_form_reopens_with_saved_values(tmp_path: Path) -> None:
    screen = Screen(tmp_path / "kitward.db")

    # Before setup the fields are empty: nothing is assumed.
    before = form_fields(screen.get().text, "/setup")
    assert [
        before[field] for field in ("name", "timezone", "currency", "tax_percent", "terms_days")
    ] == [""] * 5

    saved = assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "14",
                "terms_days": "30",
            },
        )
    )

    # After saving, the form carries the saved values back — in the
    # save response and on a fresh page load — so changing one field
    # never means retyping the other four.
    for page in (saved.text, screen.get().text):
        fields = form_fields(page, "/setup")
        assert fields["name"] == "Harbor Hire"
        assert fields["timezone"] == "Africa/Cairo"
        assert fields["currency"] == "EGP"
        assert fields["tax_percent"] == "14"
        assert fields["terms_days"] == "30"

    # Changing only the payment terms, submitting the form as
    # rendered, keeps every other saved value.
    assert_ok(screen.post("/setup", {"terms_days": "45"}))
    fields = form_fields(screen.get().text, "/setup")
    assert fields["terms_days"] == "45"
    assert fields["name"] == "Harbor Hire"
    assert fields["tax_percent"] == "14"
    assert rows(
        screen.db_path,
        "SELECT name, timezone, currency, tax_percent, terms_days FROM shop_settings",
    ) == [("Harbor Hire", "Africa/Cairo", "EGP", 14, 45)]


def test_utf16_upload_preview_names_the_encoding(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    data = "code,name,contact,credit_limit\nCUST-9,نادية لطفي,,300.00\n".encode("utf-16-le")
    preview = screen.preview("customers", data, filename="customers.csv")
    assert preview.status == 400, preview
    assert "UTF-16" in preview.text
    assert "UTF-8" in preview.text
    assert count(screen.db_path, "customers") == 0


def test_cross_site_fetch_metadata_and_foreign_referer_are_403(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    fields = form_fields(screen.get().text, "/setup")
    fields.update(
        {
            "name": "Evil Hire",
            "timezone": "Africa/Cairo",
            "currency": "USD",
            "tax_percent": "99",
            "terms_days": "1",
        }
    )
    body = urlencode(fields).encode()
    base = {"content-type": "application/x-www-form-urlencoded", "content-length": str(len(body))}
    # No Origin at all: the explicit cross-site signals alone refuse,
    # and the saved setup does not move.
    for signal in (
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"referer": "https://example.com/attack.html"},
        {"referer": "http://example.com/attack.html"},
    ):
        reply = screen.request("POST", "/setup", body, {**base, **signal})
        assert reply.status == 403, (signal, reply)
        assert rows(screen.db_path, "SELECT name, currency, tax_percent FROM shop_settings") == [
            ("Harbor Hire", "EGP", 0)
        ]
    # A cross-site GET is an ordinary link click, not a mutation.
    landing = screen.request(
        "GET", "/", b"", {"sec-fetch-site": "cross-site", "referer": "https://example.com/"}
    )
    assert landing.status == 200, landing
    # The screen's own form habits still save: same-origin fetch
    # metadata with a local Referer, no Origin needed.
    fields["name"] = "Harbor Hire Renamed"
    own_body = urlencode(fields).encode()
    own = screen.request(
        "POST",
        "/setup",
        own_body,
        {
            "content-type": "application/x-www-form-urlencoded",
            "content-length": str(len(own_body)),
            "sec-fetch-site": "same-origin",
            "referer": f"{ORIGIN}/",
        },
    )
    assert_ok(own)
    assert rows(screen.db_path, "SELECT name FROM shop_settings") == [("Harbor Hire Renamed",)]


def test_utf32_upload_preview_names_the_encoding(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    for encoding in ("utf-32-be", "utf-32"):
        data = "code,name,contact,credit_limit\nCUST-9,نادية لطفي,,300.00\n".encode(encoding)
        preview = screen.preview("customers", data, filename="customers.csv")
        assert preview.status == 400, preview
        assert "UTF-32" in preview.text
        assert "UTF-16" not in preview.text
        assert "UTF-8" in preview.text
    assert count(screen.db_path, "customers") == 0


def test_other_local_port_and_fetch_none_are_403(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    fields = form_fields(screen.get().text, "/setup")
    fields.update(
        {
            "name": "Evil Hire",
            "timezone": "Africa/Cairo",
            "currency": "USD",
            "tax_percent": "99",
            "terms_days": "1",
        }
    )
    body = urlencode(fields).encode()
    base = {"content-type": "application/x-www-form-urlencoded", "content-length": str(len(body))}
    # Another program on this same computer, on another port, is not
    # this screen: its Origin, its Referer, and a fetch the browser
    # labels "none" (typed or bookmarked, never this form) all refuse.
    for signal in (
        {"origin": "http://127.0.0.1:9999"},
        {"origin": "http://localhost:9999"},
        {"referer": "http://127.0.0.1:9999/attack.html"},
        {"sec-fetch-site": "none"},
    ):
        reply = screen.request("POST", "/setup", body, {**base, **signal})
        assert reply.status == 403, (signal, reply)
        assert rows(screen.db_path, "SELECT name, currency, tax_percent FROM shop_settings") == [
            ("Harbor Hire", "EGP", 0)
        ]
    # The screen's own origin, port included, still saves.
    fields["name"] = "Harbor Hire Renamed"
    own_body = urlencode(fields).encode()
    own = screen.request(
        "POST",
        "/setup",
        own_body,
        {
            "content-type": "application/x-www-form-urlencoded",
            "content-length": str(len(own_body)),
            "origin": ORIGIN,
            "sec-fetch-site": "same-origin",
            "referer": f"{ORIGIN}/",
        },
    )
    assert_ok(own)
    assert rows(screen.db_path, "SELECT name FROM shop_settings") == [("Harbor Hire Renamed",)]


def _asset_form(code: str, name: str, serial: str) -> dict[str, str]:
    return {
        "code": code,
        "name": name,
        "category_code": "TOOLS",
        "depot_code": "MAIN",
        "daily_rate": "25.00",
        "deposit": "100.00",
        "replacement": "450.00",
        "serial": serial,
    }


def test_manual_asset_serial_shares_import_validation(tmp_path: Path) -> None:
    # Walk 7 stops: the asset form took a Cyrillic homoglyph, a double
    # space and a zero-width space in the serial beside the clean plate,
    # though import refuses each by name. Manual entry refuses the same.
    screen = make_screen(tmp_path)
    add_registry(screen)
    assert_ok(screen.post("/asset", _asset_form("LIFT-30", "Lift", "SN11-001")))
    refused = [
        # Cyrillic capital O (U+041E) where the plate has a zero.
        ("LIFT-31", "SN11-0\u041e1", "Cyrillic", "U+041E", "looks like", "SN11-001"),
        ("LIFT-32", "SN11  002", "repeated spaces", "SN11 002", "", ""),
        ("LIFT-34", "SN11\u200b-003", "zero-width space", "SN11-003", "", ""),
        ("LIFT-36", "SN11\u00a0004", "non-breaking space", "look-alike space", "", ""),
        # The clean plate itself, and in other letter case, is one machine.
        ("LIFT-37", "SN11-001", "already belongs to asset", "LIFT-30", "", ""),
        ("LIFT-38", "sn11-001", "already belongs to asset", "LIFT-30", "", ""),
    ]
    for code, serial, *named in refused:
        reply = assert_refused(screen.post("/asset", _asset_form(code, "Lift", serial)))
        for wording in named:
            if wording:
                assert wording in reply.text, (serial, reply.text)
        # The refusal names the fix and the form is there to correct in.
        assert form_fields(reply.text, "/asset")
    assert rows(screen.db_path, "SELECT code, serial FROM assets ORDER BY code") == [
        ("DRILL-1", ""),
        ("LIFT-30", "SN11-001"),
    ]
    # Good paths unchanged: a single visible space in a serial lands.
    assert_ok(screen.post("/asset", _asset_form("LIFT-33", "Lift", "SN11 002")))
    assert rows(screen.db_path, "SELECT serial FROM assets WHERE code = 'LIFT-33'") == [
        ("SN11 002",)
    ]


def test_manual_names_with_no_letter_or_digit_are_refused(tmp_path: Path) -> None:
    # Walk 7 stops: the category form took a combining-marks-only name
    # and the asset form a tatweel-only name, though import refuses
    # both as missing. Manual entry refuses the same, naming what the
    # name is made of, and the form stays there to correct in.
    screen = make_screen(tmp_path)
    add_registry(screen)
    category = assert_refused(screen.post("/category", {"code": "CAT-9", "name": "\u064b\u064c"}))
    assert "combining marks" in category.text
    assert "no letter or digit" in category.text
    assert form_fields(category.text, "/category")
    asset = assert_refused(screen.post("/asset", _asset_form("LIFT-35", "\u0640\u0640\u0640", "")))
    assert "tatweel" in asset.text
    assert "no letter or digit" in asset.text
    assert form_fields(asset.text, "/asset")
    depot = assert_refused(screen.post("/depot", {"code": "DEP-9", "name": "\u200b\u200b"}))
    assert "invisible" in depot.text
    assert form_fields(depot.text, "/depot")
    assert count(screen.db_path, "categories") == 1
    assert count(screen.db_path, "assets") == 1
    assert count(screen.db_path, "depots") == 1
    # Good paths unchanged: a vocalised Arabic name and a digit name land.
    assert_ok(screen.post("/category", {"code": "CAT-10", "name": "سَلْمَى"}))
    assert_ok(screen.post("/asset", _asset_form("LIFT-39", "3M Lift", "")))
    assert rows(screen.db_path, "SELECT name FROM categories WHERE code = 'CAT-10'") == [("سَلْمَى",)]


def test_refused_asset_form_keeps_typed_values(tmp_path: Path) -> None:
    # Walk 8 stop: a refused asset came back as an empty form, so the
    # clerk retyped code, name, rate, deposit and replacement to fix
    # one field. The refusal returns every typed value, choices
    # included, and correcting only the wrong field then lands it.
    screen = make_screen(tmp_path)
    add_registry(screen)
    assert_ok(screen.post("/depot", {"code": "YARD", "name": "Yard depot"}))
    assert_ok(screen.post("/category", {"code": "LIFTS", "name": "Lifts"}))
    typed = {
        "code": "LIFT-40",
        "name": 'Lift "quoted" & <tagged>',
        "category_code": "LIFTS",
        "depot_code": "YARD",
        "daily_rate": "31.50",
        "deposit": "120.00",
        "replacement": "900.00",
        "serial": "SN9\u200b-002",
    }
    reply = assert_refused(screen.post("/asset", typed))
    assert "zero-width space" in reply.text
    kept = form_fields(reply.text, "/asset")
    for field, value in typed.items():
        assert kept[field] == value, field
    assert count(screen.db_path, "assets") == 1
    # Correct only the serial, in the form as it came back.
    assert_ok(screen.post("/asset", {"serial": "SN9-002"}, page=reply.text))
    assert rows(
        screen.db_path,
        "SELECT a.code, a.name, c.code, d.code, a.daily_rate_cents,"
        " a.deposit_cents, a.replacement_cents, a.serial FROM assets a"
        " JOIN categories c ON c.id = a.category_id"
        " JOIN depots d ON d.id = a.depot_id WHERE a.code = 'LIFT-40'",
    ) == [("LIFT-40", typed["name"], "LIFTS", "YARD", 3150, 12000, 90000, "SN9-002")]


def test_restore_over_existing_names_the_overwrite_box(tmp_path: Path) -> None:
    # Walk 8 stop: restoring over an existing file was refused with
    # only "already exists", never naming the box that allows it.
    screen = make_screen(tmp_path)
    add_registry(screen)
    backup_file = tmp_path / "backup.db"
    restored = tmp_path / "restored.db"
    assert_ok(screen.post("/backup", {"destination": str(backup_file)}))
    assert_ok(screen.post("/restore", {"source": str(backup_file), "destination": str(restored)}))
    before = restored.read_bytes()
    reply = assert_refused(
        screen.post("/restore", {"source": str(backup_file), "destination": str(restored)})
    )
    assert "already exists" in reply.text
    assert "tick &quot;Overwrite the destination if it already exists&quot;" in reply.text
    assert restored.read_bytes() == before
    # Ticking the named box is the way through, and it works.
    assert_ok(
        screen.post(
            "/restore",
            {"source": str(backup_file), "destination": str(restored), "overwrite": "true"},
        )
    )


def taxed_rental(tmp_path: Path) -> tuple[Screen, str]:
    """A returned 2-day drill rental: charges 50.00, tax 10% = 5.00."""
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "10",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2027,29/12/2027\n",
            filename="bookings.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": "100.00", "at": "2027-12-27T09:00"}))
    assert_ok(
        screen.post(
            f"{base}/return", {"at": "2027-12-29T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    assert rows(screen.db_path, "SELECT SUM(amount_cents) FROM charges") == [(5000,)]
    return screen, base


def test_payment_prefilled_including_tax_until_zero(tmp_path: Path) -> None:
    # Walk 9 stop: the form was prefilled tax-excluded (50.00 on a
    # 55.00 invoice) and vanished once that was paid, leaving the
    # 5.00 tax with no screen way to collect it.
    screen, base = taxed_rental(tmp_path)
    home = screen.get()
    assert "balance due including tax 55.00 EGP" in home.text
    assert form_fields(home.text, f"{base}/pay")["amount"] == "55.00"
    # Paying the charges alone leaves the tax due, and the form stays,
    # now prefilled with exactly the tax.
    assert_ok(screen.post(f"{base}/pay", {"amount": "50.00", "method": "cash"}))
    home = screen.get()
    assert "balance due including tax 5.00 EGP" in home.text
    assert form_fields(home.text, f"{base}/pay")["amount"] == "5.00"
    # The balances table agrees: 5.00 owed incl. tax, not 0.00.
    assert "Balance owed incl. tax" in home.text
    assert "<td>5.00 EGP</td>" in home.text
    # Paying the tax closes the invoice and the form goes away.
    assert_ok(screen.post(f"{base}/pay", {"amount": "5.00", "method": "cash"}))
    home = screen.get()
    assert "balance due including tax 0.00 EGP" in home.text
    assert f'action="{base}/pay"' not in home.text
    assert rows(
        screen.db_path, "SELECT SUM(amount_cents) FROM payments WHERE kind = 'payment'"
    ) == [(5500,)]


def test_overpayment_refused_and_payment_correctable(tmp_path: Path) -> None:
    # Walk 9 stop: 999.00 against a small balance recorded at once,
    # with no confirmation and no correction path on the screen.
    screen, base = taxed_rental(tmp_path)
    reply = assert_refused(screen.post(f"{base}/pay", {"amount": "999.00"}))
    assert "944.00 EGP more than the 55.00 EGP balance due including tax" in reply.text
    assert "nothing was recorded" in reply.text
    assert rows(screen.db_path, "SELECT COUNT(*) FROM payments WHERE kind = 'payment'") == [(0,)]
    # A payment entered by mistake can be handed back from the screen,
    # in part or in full, and the balance due follows.
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "cash"}))
    home = screen.get()
    assert f'action="{base}/correct-payment"' in home.text
    reply = assert_refused(screen.post(f"{base}/correct-payment", {"amount": "56.00"}))
    assert "more than the 55.00 EGP recorded as paid" in reply.text
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": "55.00", "method": "cash"}))
    home = screen.get()
    assert "balance due including tax 55.00 EGP" in home.text
    assert form_fields(home.text, f"{base}/pay")["amount"] == "55.00"
    # And the booking can simply be paid again, correctly this time.
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "card"}))
    home = screen.get()
    assert "balance due including tax 0.00 EGP" in home.text


def test_tax_change_does_not_rewrite_paid_invoice(tmp_path: Path) -> None:
    # Walk 10 stop: after the 55.00 invoice (50.00 + 10% tax) was paid
    # in full, saving setup at a new tax percent recomputed it at the
    # new rate and invented a negative balance.
    screen, base = taxed_rental(tmp_path)
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "cash"}))
    assert_ok(screen.post("/setup", {"tax_percent": "20"}))
    home = screen.get()
    assert "tax 10% = 5.00 EGP" in home.text
    assert "total 55.00 EGP" in home.text
    assert "balance due including tax 0.00 EGP" in home.text
    assert "-5.00 EGP" not in home.text
    invoice = screen.get(f"{base}/invoice")
    assert "Tax 10%: 5.00 EGP" in invoice.text
    assert "Balance due 0.00 EGP" in invoice.text
    # A rental checked out after the change takes the new rate: the
    # same drill for two more days is 50.00 + 20% = 60.00.
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,05/01/2028,07/01/2028\n",
            filename="bookings2.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    second = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    base2 = f"/reservations/{second}"
    # The returned drill sits in turnaround (cleaning/inspection) and
    # checkout is refused until an operator marks it ready; the screen
    # has no turnaround control yet, so the operator step is the module
    # call the CLI wraps.
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from kitward import turnaround
    from kitward.store import Store

    with Store.open(screen.db_path) as store:
        turnaround.mark_ready(
            store,
            "operator",
            "DRILL-1",
            at=datetime(2028, 1, 4, 9, 0, tzinfo=ZoneInfo("Africa/Cairo")),
        )
    assert_ok(
        screen.post(f"{base2}/checkout", {"deposit_held": "100.00", "at": "2028-01-05T09:00"})
    )
    assert_ok(
        screen.post(
            f"{base2}/return", {"at": "2028-01-07T09:00", "damage": "0.00", "cleaning": "0.00"}
        )
    )
    home = screen.get()
    assert "tax 20% = 10.00 EGP" in home.text
    assert "balance due including tax 60.00 EGP" in home.text
    # The first invoice is still untouched beside it.
    assert "tax 10% = 5.00 EGP" in home.text


def test_deposit_applied_to_balance_leaves_held_and_correction_frees_it(tmp_path: Path) -> None:
    # Walk 12 stop: refund part of the 100.00 deposit, keep the rest
    # against the balance with method "deposit" — held stayed at the
    # applied amount forever and correcting it freed nothing.
    screen, base = taxed_rental(tmp_path)
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "40.00", "method": "cash"}))
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "deposit"}))
    home = screen.get()
    assert "balance due including tax 0.00 EGP" in home.text
    assert (
        "Deposit held 100.00 EGP, refunded 40.00 EGP, "
        "applied to balance 55.00 EGP, remaining 5.00 EGP" in home.text
    )
    # Balances table: only the unspent 5.00 is still held.
    assert "<td>5.00 EGP</td></tr>" in home.text
    assert form_fields(home.text, f"{base}/refund-deposit")["amount"] == "5.00"
    # Correcting the deposit payment frees it: balance back up, the
    # 55.00 refundable again beside the 5.00 never applied.
    reply = assert_ok(screen.post(f"{base}/correct-payment", {"amount": "55.00"}))
    assert "55.00 EGP of deposit kept against the balance is refundable again" in reply.text
    home = screen.get()
    assert "balance due including tax 55.00 EGP" in home.text
    assert "remaining 60.00 EGP" in home.text
    assert "<td>60.00 EGP</td></tr>" in home.text
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": "60.00", "method": "cash"}))
    home = screen.get()
    assert "remaining 0.00 EGP" in home.text
    assert f'action="{base}/refund-deposit"' not in home.text


def test_currency_change_refused_once_rentals_exist(tmp_path: Path) -> None:
    # Walk 12 stop: saving setup with USD relabelled every issued EGP
    # invoice at the same numbers, with no warning.
    screen, base = taxed_rental(tmp_path)
    assert_ok(screen.post(f"{base}/pay", {"amount": "55.00", "method": "cash"}))
    reply = assert_refused(screen.post("/setup", {"currency": "USD", "timezone": "UTC"}))
    assert reply.status == 409
    assert "currency cannot change from EGP to USD" in reply.text
    assert "invoices were issued in EGP" in reply.text
    assert "Nothing was saved" in reply.text
    # Setup, invoice and balances still read EGP at the same amounts.
    assert rows(screen.db_path, "SELECT currency, timezone FROM shop_settings") == [
        ("EGP", "Africa/Cairo")
    ]
    invoice = screen.get(f"{base}/invoice")
    assert "Total 55.00 EGP" in invoice.text
    assert "USD" not in invoice.text
    home = screen.get()
    assert "total 55.00 EGP" in home.text
    # Other setup fields still save, and before any rental a currency
    # correction is still allowed.
    assert_ok(screen.post("/setup", {"tax_percent": "20"}))
    fresh = Screen(tmp_path / "fresh.db")
    assert_ok(
        fresh.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "10",
                "terms_days": "14",
            },
        )
    )
    assert_ok(fresh.post("/setup", {"currency": "USD"}))
    assert rows(fresh.db_path, "SELECT currency FROM shop_settings") == [("USD",)]


def test_deposit_held_differing_needs_confirmation(tmp_path: Path) -> None:
    # Walk 10 stop: holding 50.00 against a 100.00 booking deposit (or
    # 200.00 against 150.00) was recorded with no word, so a dropped
    # digit left the shop under-secured and unflagged.
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "10",
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    import_customers(screen, GOOD_CUSTOMER)
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,DRILL-1,27/12/2027,29/12/2027\n",
            filename="bookings.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"
    # Short, unconfirmed: refused by name, nothing checked out.
    reply = assert_refused(
        screen.post(f"{base}/checkout", {"deposit_held": "50.00", "at": "2027-12-27T09:00"})
    )
    assert reply.status == 409
    assert "50.00 EGP short of the booking deposit of 100.00 EGP" in reply.text
    assert "nothing was checked out" in reply.text
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    # Over, unconfirmed: refused the same way.
    reply = assert_refused(
        screen.post(f"{base}/checkout", {"deposit_held": "200.00", "at": "2027-12-27T09:00"})
    )
    assert "100.00 EGP more than the booking deposit of 100.00 EGP" in reply.text
    assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    # Confirmed short: recorded, named in the reply, and flagged on
    # the booking until the deposit is settled.
    reply = assert_ok(
        screen.post(
            f"{base}/checkout",
            {"deposit_held": "50.00", "at": "2027-12-27T09:00", "deposit_differs_ok": "true"},
        )
    )
    assert "50.00 EGP short of the 100.00 EGP booking deposit" in reply.text
    home = screen.get()
    assert (
        "Deposit shortfall: held 50.00 EGP is 50.00 EGP short of the "
        "100.00 EGP booking deposit" in home.text
    )


def test_over_holding_deposit_needs_the_box_ticked(tmp_path: Path) -> None:
    # Walk 14 stop, exact amounts: holding 200.00 against a 150.00
    # booking deposit with the box unticked must refuse, like holding
    # less does; an extra digit (2000.00) must not record a refund
    # liability the shop never took. The form is filled as rendered,
    # so the unticked box sends nothing, as a browser sends it.
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": "Africa/Cairo",
                "currency": "EGP",
                "tax_percent": "14",
                "terms_days": "30",
            },
        )
    )
    add_registry(screen)
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": "SAW-1",
                "name": "Saw",
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": "40.00",
                "deposit": "150.00",
                "replacement": "800.00",
            },
        )
    )
    import_customers(screen, GOOD_CUSTOMER)
    preview = assert_ok(
        screen.preview(
            "bookings",
            b"customer_code,asset_code,starts_on,ends_on\nCUST-1,SAW-1,28/12/2027,29/12/2027\n",
            filename="bookings.csv",
            date_format="%d/%m/%Y",
        )
    )
    applied, _fields = screen.apply("bookings", preview)
    assert_ok(applied)
    reservation_id = rows(screen.db_path, "SELECT id FROM reservations")[0][0]
    base = f"/reservations/{reservation_id}"
    fields = form_fields(screen.get().text, f"{base}/checkout")
    assert "deposit_differs_ok" not in fields
    for held in ("200.00", "2000.00"):
        reply = assert_refused(
            screen.post(f"{base}/checkout", {"deposit_held": held, "at": "2027-12-28T10:00"})
        )
        assert reply.status == 409
        assert "more than the booking deposit of 150.00 EGP" in reply.text
        assert "nothing was checked out" in reply.text
        assert rows(screen.db_path, "SELECT COUNT(*) FROM rentals") == [(0,)]
    # Ticked, the same 200.00 is recorded deliberately and named.
    reply = assert_ok(
        screen.post(
            f"{base}/checkout",
            {"deposit_held": "200.00", "at": "2027-12-28T10:00", "deposit_differs_ok": "true"},
        )
    )
    assert "50.00 EGP more than the 150.00 EGP booking deposit" in reply.text
    assert rows(screen.db_path, "SELECT deposit_held_cents FROM rentals") == [(20000,)]
