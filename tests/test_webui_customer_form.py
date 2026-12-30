"""Adding a customer on the screen, without importing a file first."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from test_webui import assert_ok, assert_refused, form_fields, make_screen, rows


def test_add_customer_with_credit_limit_75_shows_75_00(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    reply = assert_ok(
        screen.post(
            "/customer",
            {
                "code": "CUST-9",
                "name": "Nile Scaffolding",
                "contact": "ops@nile.example",
                "credit_limit": "75",
            },
        )
    )
    assert "Customer CUST-9 (Nile Scaffolding) added" in reply.text
    assert "credit limit 75.00 EGP" in reply.text
    assert "CUST-9 — Nile Scaffolding" in reply.text
    assert "Africa/Cairo" in reply.text
    assert rows(
        screen.db_path, "SELECT code, name, contact, credit_limit_cents, blocked FROM customers"
    ) == [("CUST-9", "Nile Scaffolding", "ops@nile.example", 7500, 0)]


def test_add_blocked_customer_without_credit(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    reply = assert_ok(
        screen.post(
            "/customer",
            {
                "code": "CUST-B",
                "name": "Blocked Builders",
                "blocked": "true",
            },
        )
    )
    assert "no credit (limit 0.00), blocked" in reply.text
    assert rows(screen.db_path, "SELECT credit_limit_cents, blocked FROM customers") == [(0, 1)]


def test_duplicate_customer_refused_and_values_kept(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    assert_ok(screen.post("/customer", {"code": "CUST-1", "name": "First"}))
    reply = assert_refused(
        screen.post(
            "/customer",
            {
                "code": "CUST-1",
                "name": "Second",
                "contact": "two@example",
                "credit_limit": "10.50",
            },
        )
    )
    kept = form_fields(reply.text, "/customer")
    assert kept["code"] == "CUST-1"
    assert kept["name"] == "Second"
    assert kept["contact"] == "two@example"
    assert kept["credit_limit"] == "10.50"
    assert rows(screen.db_path, "SELECT name FROM customers") == [("First",)]


def test_missing_name_and_negative_credit_refused_with_reason(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    reply = assert_refused(screen.post("/customer", {"code": "CUST-2", "name": ""}))
    assert "customer name is required" in reply.text
    assert form_fields(reply.text, "/customer")["code"] == "CUST-2"

    reply = assert_refused(
        screen.post(
            "/customer",
            {
                "code": "CUST-3",
                "name": "Negative",
                "credit_limit": "-5",
            },
        )
    )
    assert "credit limit" in reply.text
    assert rows(screen.db_path, "SELECT COUNT(*) FROM customers") == [(0,)]


def test_customer_read_error_is_not_an_empty_shop(tmp_path: Path) -> None:
    screen = make_screen(tmp_path)
    assert_ok(screen.post("/customer", {"code": "CUST-1", "name": "First"}))
    connection = sqlite3.connect(screen.db_path)
    try:
        connection.execute("ALTER TABLE customers RENAME COLUMN contact TO contact_x")
        connection.commit()
    finally:
        connection.close()
    reply = screen.request("GET", "/")
    assert reply.status >= 400, reply
    assert "could not be read" in reply.text
    assert "No customers yet" not in reply.text
