"""Editing and blocking an existing customer from the counter screen."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from test_webui import (
    Screen,
    assert_ok,
    assert_refused,
    form_fields,
    import_customers,
    make_screen,
    rows,
)

CUSTOMER_75 = (
    b"code,name,contact,credit_limit\nCUST-1,Harbor Build Ltd,ops@harborbuild.example,75\n"
)


def screen_with_customer(tmp_path: Path) -> Screen:
    screen = make_screen(tmp_path)
    import_customers(screen, CUSTOMER_75)
    return screen


def customer_row(screen: Screen) -> tuple[object, ...]:
    return rows(
        screen.db_path,
        "SELECT code, name, contact, credit_limit_cents, blocked FROM customers",
    )[0]


def test_customer_edit_and_block_from_screen(tmp_path: Path) -> None:
    screen = screen_with_customer(tmp_path)
    home = screen.get()
    # 75 means 75.00, in the table and prefilled in the edit form, and
    # the registration time is shop time, labelled.
    assert "75.00 EGP" in home.text
    assert "75 EGP" not in home.text.replace("75.00 EGP", "")
    fields = form_fields(home.text, "/customers/CUST-1/edit")
    assert fields["name"] == "Harbor Build Ltd"
    assert fields["contact"] == "ops@harborbuild.example"
    assert fields["credit_limit"] == "75.00"
    assert "Registered" in home.text and "Africa/Cairo" in home.text
    assert "/customers/CUST-1/block" in home.text

    saved = assert_ok(
        screen.post(
            "/customers/CUST-1/edit",
            {
                "name": "Harbor Build Group",
                "contact": "yard@harborbuild.example",
                "credit_limit": "80.50",
            },
        )
    )
    assert "80.50 EGP" in saved.text
    assert customer_row(screen) == (
        "CUST-1",
        "Harbor Build Group",
        "yard@harborbuild.example",
        8050,
        0,
    )
    assert rows(screen.db_path, "SELECT action FROM audit_log WHERE action = 'customer.update'")

    blocked = assert_ok(screen.post("/customers/CUST-1/block"))
    assert "blocked" in blocked.text
    assert customer_row(screen)[4] == 1
    assert "/customers/CUST-1/unblock" in screen.get().text

    # Saving an edit never silently unblocks the account.
    assert_ok(screen.post("/customers/CUST-1/edit", {"contact": "new@example"}))
    assert customer_row(screen)[4] == 1

    assert_ok(screen.post("/customers/CUST-1/unblock"))
    assert customer_row(screen)[4] == 0


def test_refused_edit_keeps_typed_values_and_changes_nothing(tmp_path: Path) -> None:
    screen = screen_with_customer(tmp_path)
    refused = assert_refused(
        screen.post(
            "/customers/CUST-1/edit",
            {"name": "Typed Name", "contact": "typed@example", "credit_limit": "abc"},
        )
    )
    assert 'value="Typed Name"' in refused.text
    assert 'value="typed@example"' in refused.text
    assert 'value="abc"' in refused.text
    assert customer_row(screen) == (
        "CUST-1",
        "Harbor Build Ltd",
        "ops@harborbuild.example",
        7500,
        0,
    )

    blank = assert_refused(screen.post("/customers/CUST-1/edit", {"name": "  "}))
    assert "customer name" in blank.text
    assert customer_row(screen)[1] == "Harbor Build Ltd"


def test_unknown_customer_and_csrf_refusals(tmp_path: Path) -> None:
    screen = screen_with_customer(tmp_path)
    fields = form_fields(screen.get().text, "/customers/CUST-1/edit")
    unknown = screen.submit("/customers/NOPE-9/edit", fields)
    assert unknown.status == 404, unknown
    assert rows(screen.db_path, "SELECT code FROM customers") == [("CUST-1",)]

    forged = dict(fields, name="Forged")
    forged["token"] = fields["token"] + "x"
    assert screen.submit("/customers/CUST-1/edit", forged).status == 403
    foreign = screen.submit("/customers/CUST-1/block", fields, origin="http://evil.example")
    assert foreign.status == 403
    assert customer_row(screen) == (
        "CUST-1",
        "Harbor Build Ltd",
        "ops@harborbuild.example",
        7500,
        0,
    )


def test_unreadable_customers_are_an_error_not_an_empty_shop(tmp_path: Path) -> None:
    screen = screen_with_customer(tmp_path)
    connection = sqlite3.connect(screen.db_path)
    try:
        connection.execute("ALTER TABLE customers RENAME COLUMN contact TO contact_x")
        connection.commit()
    finally:
        connection.close()
    reply = screen.request("GET", "/")
    assert reply.status == 500, reply
    assert "could not be read" in reply.text
    assert "not an empty shop" in reply.text
    assert "No customers yet" not in reply.text
