"""Shared counter-screen drivers for the money-screens test files.

One copy of the shop, booking, balance-due and setup shapes those
files used to repeat: every caller keeps its own hand figures and
expected numbers, only the form-driving steps live here.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any

from kitward.ledger_reports import customer_statement
from kitward.store import Store
from test_webui import (
    GOOD_CUSTOMER,
    Screen,
    add_registry,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)


def two_customers(
    credit_limit: str = "500.00",
    second_name: str = "Delta Fitout",
    second_contact: str = "crew@deltafitout.example",
) -> bytes:
    return (
        b"code,name,contact,credit_limit\n"
        + f"CUST-1,Harbor Build Ltd,ops@harborbuild.example,{credit_limit}\n".encode()
        + f"CUST-2,{second_name},{second_contact},{credit_limit}\n".encode()
    )


def money_shop(tmp_path: Path, customers: bytes = GOOD_CUSTOMER) -> Screen:
    screen = make_screen(tmp_path)
    add_registry(screen)
    import_customers(screen, customers)
    return screen


def setup_counter_shop(
    tmp_path: Path,
    timezone: str = "Africa/Cairo",
    tax_percent: str = "0",
    currency: str = "EGP",
) -> Screen:
    screen = Screen(tmp_path / "kitward.db")
    assert_ok(
        screen.post(
            "/setup",
            {
                "name": "Harbor Hire",
                "timezone": timezone,
                "currency": currency,
                "tax_percent": tax_percent,
                "terms_days": "14",
            },
        )
    )
    add_registry(screen)
    return screen


def add_asset(screen: Screen, code: str, name: str, daily_rate: str, deposit: str) -> None:
    assert_ok(
        screen.post(
            "/asset",
            {
                "code": code,
                "name": name,
                "category_code": "TOOLS",
                "depot_code": "MAIN",
                "daily_rate": daily_rate,
                "deposit": deposit,
                "replacement": "300.00",
            },
        )
    )


def post_booking(
    screen: Screen,
    starts_on: str,
    ends_on: str,
    customer_code: str = "CUST-1",
    asset_codes: str = "DRILL-1",
) -> object:
    return screen.post(
        "/booking",
        {
            "customer_code": customer_code,
            "asset_codes": asset_codes,
            "starts_on": starts_on,
            "ends_on": ends_on,
        },
    )


def book_reservation(
    screen: Screen,
    starts_on: str,
    ends_on: str,
    customer_code: str = "CUST-1",
    asset_codes: str = "DRILL-1",
) -> str:
    assert_ok(post_booking(screen, starts_on, ends_on, customer_code, asset_codes))
    reservation_id = int(rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0])
    return f"/reservations/{reservation_id}"


def balance_due(screen: Screen, base: str) -> str:
    text = screen.get(f"{base}/invoice").text
    # Money recorded after the invoice was issued does not rewrite
    # the sent document; today's balance is the Since issue line.
    match = re.search(r"balance due now ([^<]+?)\.</p>", text) or re.search(
        r"Balance due ([^<]+)", text
    )
    assert match is not None
    return match.group(1)


def post_setup(screen: Screen, **values: str) -> object:
    fields = {
        "name": "Harbor Hire",
        "timezone": "Africa/Cairo",
        "currency": "EGP",
        "tax_percent": "0",
        "terms_days": "14",
    }
    fields.update(values)
    return screen.post("/setup", fields)


def hire_and_return(
    screen: Screen,
    base: str,
    checkout_at: str,
    return_at: str,
    damage: str | None = None,
    deposit: str = "100.00",
    cleaning: str | None = None,
) -> None:
    checkout(screen, base, checkout_at, deposit)
    extra = {} if cleaning is None else {"cleaning": cleaning}
    return_asset(screen, base, return_at, damage, **extra)


def checkout(screen: Screen, base: str, at: str, deposit: str = "100.00") -> None:
    assert_ok(screen.post(f"{base}/checkout", {"deposit_held": deposit, "at": at}))


def return_asset(
    screen: Screen, base: str, at: str, damage: str | None = None, **extra: str
) -> None:
    fields = {"at": at, **extra}
    if damage is not None:
        fields["damage"] = damage
    assert_ok(screen.post(f"{base}/return", fields))


def pay(screen: Screen, base: str, amount: str, method: str = "cash") -> None:
    assert_ok(screen.post(f"{base}/pay", {"amount": amount, "method": method}))


def refund(screen: Screen, base: str, amount: str, method: str = "cash") -> None:
    assert_ok(screen.post(f"{base}/refund-deposit", {"amount": amount, "method": method}))


def correct_payment(screen: Screen, base: str, amount: str, method: str) -> None:
    assert_ok(screen.post(f"{base}/correct-payment", {"amount": amount, "method": method}))


def move_booking(screen: Screen, base: str, starts_on: str, ends_on: str) -> object:
    return screen.post(f"{base}/modify", {"starts_on": starts_on, "ends_on": ends_on})


def assert_due(screen: Screen, base: str, expected: str) -> None:
    assert balance_due(screen, base) == expected


def pay_expect_due(screen: Screen, base: str, amount: str, method: str, expected_due: str) -> None:
    pay(screen, base, amount, method)
    assert_due(screen, base, expected_due)


def correct_expect_due(
    screen: Screen, base: str, amount: str, method: str, expected_due: str
) -> None:
    correct_payment(screen, base, amount, method)
    assert_due(screen, base, expected_due)


def pay_and_refund(
    screen: Screen,
    base: str,
    pay_amount: str = "50.00",
    refund_amount: str = "100.00",
    method: str = "cash",
    due: str | None = "0.00 EGP",
) -> None:
    pay(screen, base, pay_amount, method)
    refund(screen, base, refund_amount)
    if due is not None:
        assert_due(screen, base, due)


def stale_form(screen: Screen, action: str, **fields: str) -> dict[str, str]:
    captured = form_fields(screen.get().text, action)
    captured.update(fields)
    return captured


def refund_once(
    screen: Screen,
    base: str,
    amount: str,
    method: str = "cash",
    stale_amount: str | None = "0.01",
) -> None:
    if stale_amount is None:
        stale = form_fields(screen.get().text, f"{base}/refund-deposit")
    else:
        stale = stale_form(screen, f"{base}/refund-deposit", amount=stale_amount, method=method)
    refund(screen, base, amount, method)
    assert_refused(screen.submit(f"{base}/refund-deposit", stale))


def statement_of(
    screen: Screen,
    customer_code: str = "CUST-1",
    starts_at: Any = None,
    ends_at: Any = None,
) -> dict[str, Any]:
    with Store.open(screen.db_path) as store:
        return customer_statement(store, customer_code, starts_at, ends_at)


def closing_of(screen: Screen, customer_code: str = "CUST-1") -> tuple[int, int]:
    statement = statement_of(screen, customer_code)
    return int(statement["closing_balance_cents"]), int(statement["closing_custody_held_cents"])


def payments_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(screen.db_path, "SELECT kind, method, amount_cents FROM payments ORDER BY id")


def charges_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(screen.db_path, "SELECT kind, amount_cents FROM charges ORDER BY id")


def assert_charges(screen: Screen, *expected: tuple[str, int]) -> None:
    assert charges_of(screen) == list(expected)


def assert_payments(screen: Screen, *expected: tuple[str, str, int]) -> None:
    assert payments_of(screen) == list(expected)


def assert_settled_payments(screen: Screen, *expected: tuple[str, str, int]) -> None:
    assert closing_of(screen) == (0, 0)
    assert_payments(screen, *expected)


def latest_reservation(screen: Screen) -> str:
    reservation_id = rows(screen.db_path, "SELECT MAX(id) FROM reservations")[0][0]
    return f"/reservations/{reservation_id}"


def month_of(
    screen: Screen, year: int, month: int, zone: Any, customer_code: str = "CUST-1"
) -> tuple[int, int, int, int]:
    statement = statement_of(
        screen,
        customer_code,
        datetime(year, month, 1, tzinfo=zone),
        datetime(year, month + 1, 1, tzinfo=zone),
    )
    return (
        int(statement["opening_balance_cents"]),
        int(statement["closing_balance_cents"]),
        int(statement["opening_custody_held_cents"]),
        int(statement["closing_custody_held_cents"]),
    )


def reservations_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(
        screen.db_path,
        "SELECT id, status, quoted_cents, deposit_cents FROM reservations ORDER BY id",
    )


def settings_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(
        screen.db_path,
        "SELECT name, timezone, currency, tax_percent, terms_days FROM shop_settings",
    )


def deposit_plan_paid(
    screen: Screen, reservation_id: int, at: datetime, total_cents: int, paid_cents: int
) -> None:
    from kitward import deposit_instalments

    with Store.open(screen.db_path) as store:
        deposit_instalments.create_plan(
            store, "operator", reservation_id, 1, at, total_cents=total_cents
        )
        deposit_instalments.record_payment(
            store, "operator", reservation_id, paid_cents, method="cash"
        )


def balance_of(screen: Screen, customer_code: str = "CUST-1") -> int:
    return closing_of(screen, customer_code)[0]


def invoice_text(screen: Screen, base: str) -> str:
    return screen.get(f"{base}/invoice").text


def refunds_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(
        screen.db_path,
        "SELECT kind, method, amount_cents FROM payments WHERE kind = 'refund' ORDER BY id",
    )


def add_customer(
    screen: Screen, code: str, name: str, credit_limit: str, contact: str = ""
) -> None:
    assert_ok(
        screen.post(
            "/customer",
            {"code": code, "name": name, "contact": contact, "credit_limit": credit_limit},
        )
    )


def december_counter_shop(
    tmp_path: Path,
    timezone: str = "Africa/Cairo",
    asset: tuple[str, str, str, str] | None = ("SAW-1", "Circular saw", "40.00", "60.00"),
) -> Screen:
    screen = setup_counter_shop(tmp_path, timezone=timezone)
    if asset is not None:
        add_asset(screen, *asset)
    add_customer(screen, "CUST-1", "Harbor Build", "300.00")
    return screen


def cli_refund_deposit(
    db: str, capsys: Any, rental_id: str, amount: str, method: str
) -> tuple[int, Any]:
    from cli_drivers import run_cli_json

    return run_cli_json(
        db, capsys, "rental", "refund-deposit", rental_id, "--amount", amount, "--method", method
    )


def _cli_pay_args(
    customer_code: str,
    rental_id: str | None,
    amount: str,
    method: str,
    kind: str | None,
    note: str | None,
) -> list[str]:
    args = ["rental", "pay", "--customer", customer_code, "--amount", amount]
    if kind is not None:
        args += ["--kind", kind]
    if rental_id is not None:
        args += ["--rental", rental_id]
    args += ["--method", method]
    if note is not None:
        args += ["--note", note]
    return args


def cli_pay_rental(
    db: str,
    capsys: Any,
    customer_code: str,
    rental_id: str,
    amount: str,
    method: str,
    kind: str | None = None,
    note: str | None = None,
) -> tuple[int, Any]:
    from cli_drivers import run_cli_json

    args = _cli_pay_args(customer_code, rental_id, amount, method, kind, note)
    return run_cli_json(db, capsys, *args)


def cli_pay_refused(
    db: str,
    capsys: Any,
    customer_code: str,
    rental_id: str | None,
    amount: str,
    method: str,
    kind: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    from cli_drivers import run_cli_json

    args = _cli_pay_args(customer_code, rental_id, amount, method, kind, note)
    code, document = run_cli_json(db, capsys, *args)
    assert code != 0, (args, document)
    assert isinstance(document, dict)
    return document


def cli_correct_refused(
    db: str,
    capsys: Any,
    rental_id: str | None,
    amount: str,
    method: str,
    customer_code: str = "CUST-1",
    note: str = "payment correction",
) -> dict[str, Any]:
    return cli_pay_refused(
        db, capsys, customer_code, rental_id, amount, method, kind="refund", note=note
    )


def cli_correct_payment(db: str, capsys: Any, rental_id: str, amount: str, method: str) -> None:
    code, document = cli_pay_rental(
        db, capsys, "CUST-1", rental_id, amount, method, kind="refund", note="payment correction"
    )
    assert code == 0, document


def booked_shop(
    tmp_path: Path,
    starts_on: str,
    ends_on: str,
    customers: bytes = GOOD_CUSTOMER,
    customer_code: str = "CUST-1",
    asset_codes: str = "DRILL-1",
) -> tuple[Screen, str]:
    screen = money_shop(tmp_path, customers)
    base = book_reservation(screen, starts_on, ends_on, customer_code, asset_codes)
    return screen, base


def assert_invoice(screen: Screen, base: str, *texts: str) -> None:
    invoice = invoice_text(screen, base)
    for text in texts:
        assert text in invoice


def returned_shop(
    tmp_path: Path, starts_on: str, ends_on: str, damage: str | None = None
) -> tuple[Screen, str]:
    screen, base = booked_shop(tmp_path, starts_on, ends_on)
    hire_and_return(screen, base, f"{starts_on}T09:00", f"{ends_on}T09:00", damage)
    return screen, base


def quoted_of(screen: Screen) -> list[tuple[Any, ...]]:
    return rows(screen.db_path, "SELECT quoted_cents, deposit_cents FROM reservations")


def month_statement(screen: Screen, year: int, month: int, zone: Any) -> dict[str, Any]:
    return statement_of(
        screen,
        "CUST-1",
        datetime(year, month, 1, tzinfo=zone),
        datetime(year, month + 1, 1, tzinfo=zone),
    )


def statement_lines(statement: dict[str, Any]) -> list[tuple[Any, Any]]:
    return [(line["kind"], line["amount_cents"]) for line in statement["lines"]]


def assert_month_boundary_statement(
    screen: Screen,
    zone: Any,
    april_lines: list[tuple[str, int]],
    april_closing_cents: int | None = None,
) -> None:
    march = month_statement(screen, 2026, 3, zone)
    april = month_statement(screen, 2026, 4, zone)
    assert statement_lines(march) == [
        ("deposit_held", 10000),
        ("rental", 5000),
    ]
    assert march["closing_balance_cents"] == 5000
    assert march["closing_custody_held_cents"] == 10000
    assert statement_lines(april) == april_lines
    assert april["opening_balance_cents"] == 5000
    assert april["opening_custody_held_cents"] == 10000
    if april_closing_cents is not None:
        assert april["closing_balance_cents"] == april_closing_cents
        assert april["closing_custody_held_cents"] == 10000


def payment_count(screen: Screen) -> Any:
    return rows(screen.db_path, "SELECT COUNT(*) FROM payments")[0][0]


def cli_pay_main(
    db: str, customer_code: str, amount: str, method: str, rental_id: str | None = None
) -> int:
    from kitward.cli import main as cli_main

    args = ["--db", db, "--actor", "reviewer", "rental", "pay", "--customer", customer_code]
    if rental_id is not None:
        args += ["--rental", rental_id]
    args += ["--amount", amount, "--method", method]
    return int(cli_main(args))


def assert_timezone_locked(screen: Screen, **values: str) -> None:
    refused = assert_refused(post_setup(screen, timezone="UTC", **values))
    assert "timezone" in refused.text.lower()
    assert settings_of(screen) == [("Harbor Hire", "Africa/Cairo", "EGP", 0, 14)]


def assert_currency_locked(screen: Screen, rename_saves: bool = False) -> None:
    reply = assert_refused(post_setup(screen, currency="USD"))
    assert "currency cannot change from EGP to USD" in reply.text
    assert rows(screen.db_path, "SELECT currency FROM shop_settings") == [("EGP",)]
    if rename_saves:
        assert_ok(post_setup(screen, name="Harbor Hire Ltd"))
        assert rows(screen.db_path, "SELECT name, currency FROM shop_settings") == [
            ("Harbor Hire Ltd", "EGP")
        ]


def shop_in_timezone(
    tmp_path: Path, timezone: str, tax_percent: str = "0", currency: str = "EGP"
) -> Screen:
    screen = setup_counter_shop(tmp_path, timezone, tax_percent, currency)
    import_customers(screen, GOOD_CUSTOMER)
    return screen
