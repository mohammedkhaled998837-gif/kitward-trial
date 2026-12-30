from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import BrokenTz, OffsetlessTz, WideTz
from kitward.errors import NotFoundError, ValidationError
from kitward.invoices import build_invoice, render_invoice_csv, render_invoice_text
from kitward.store import Store

NOW = "2026-01-01T08:00:00Z"
ISSUED = datetime(2026, 1, 10, 9, 30, tzinfo=timezone.utc)
LONG_NOTE = (
    "insurer settlement for the cracked housing and bent frame reported "
    "at return inspection, agreed with the customer on site"
)


def seed(store: Store) -> None:
    """One returned rental spanning two depots, fully charged and part paid."""
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO depots(id, code, name, address, created_at) VALUES (?, ?, ?, ?, ?)",
            [
                (1, "NORTH", "North depot", "1 Yard Road", NOW),
                (2, "SOUTH", "South depot", "", NOW),
            ],
        )
        conn.execute(
            "INSERT INTO customers(id, code, name, contact, created_at) "
            "VALUES (1, 'ACME', 'Acme Builders', 'ops@acme.example', ?)",
            (NOW,),
        )
        conn.execute(
            "INSERT INTO categories(id, code, name, created_at) VALUES (1, 'TOOLS', 'Tools', ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO assets(id, code, name, category_id, depot_id, "
            "daily_rate_cents, deposit_cents, replacement_cents, created_at) "
            "VALUES (?, ?, ?, 1, ?, 5000, 35000, 90000, ?)",
            [(1, "GEN-1", "Generator", 1, NOW), (2, "SAW-1", "Circular saw", 2, NOW)],
        )
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES "
            "(7, 1, '2026-01-01T08:00:00Z', '2026-01-03T08:00:00Z', 'fulfilled', "
            "10001, 70000, ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (7, ?, 5000, 35000)",
            [(1,), (2,)],
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES "
            "(7, 7, '2026-01-01T08:00:00Z', '2026-01-03T08:00:00Z', "
            "'2026-01-04T09:00:00Z', 'returned', 70000, ?)",
            (NOW,),
        )
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (7, ?, ?, ?, ?)",
            [
                ("rental", 10001, "quoted rental", NOW),
                ("late", 2500, "1 late day", NOW),
                ("damage", 4000, "cracked housing", NOW),
                ("damage", -1500, LONG_NOTE, NOW),
                ("cleaning", 999, "", NOW),
            ],
        )
        conn.executemany(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, "
            "method, note, created_at) VALUES (1, 7, ?, ?, '', ?, ?)",
            [
                ("deposit", 70000, "deposit held at checkout", NOW),
                ("payment", 5000, "", NOW),
                ("writeoff", 1000, "goodwill", NOW),
                ("refund", 500, "overcharged cleaning", NOW),
                ("refund", 20000, "deposit refund: part returned", NOW),
            ],
        )


def seed_simple_rental(store: Store, rental_id: int, charges: list[tuple[str, int]]) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (?, 1, '2026-01-01T08:00:00Z', "
            "'2026-01-02T08:00:00Z', 'fulfilled', ?)",
            (rental_id, NOW),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, 1, 5000, 35000)",
            (rental_id,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, "
            "status, deposit_held_cents, created_at) VALUES "
            "(?, ?, '2026-01-01T08:00:00Z', '2026-01-02T08:00:00Z', 'out', 0, ?)",
            (rental_id, rental_id, NOW),
        )
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
            "VALUES (?, ?, ?, '', ?)",
            [(rental_id, kind, amount, NOW) for kind, amount in charges],
        )


def test_invoice_totals_grouping_and_custody(store: Store) -> None:
    seed(store)
    invoice = build_invoice(store, 7, tax_percent=10, issued_at=ISSUED, payment_terms_days=14)

    assert invoice["invoice_number"] == "INV-2026-000007"
    assert invoice["issued_at"] == "2026-01-10T09:30:00Z"
    # Due the entered 14 days after the rental due instant.
    assert invoice["due_date"] == "2026-01-17T08:00:00Z"
    assert invoice["customer"] == {
        "code": "ACME",
        "name": "Acme Builders",
        "contact": "ops@acme.example",
    }
    assert [depot["code"] for depot in invoice["depots"]] == ["NORTH", "SOUTH"]
    assert [asset["code"] for asset in invoice["assets"]] == ["GEN-1", "SAW-1"]
    assert [(line["kind"], line["count"], line["amount_cents"]) for line in invoice["lines"]] == [
        ("rental", 1, 10001),
        ("late", 1, 2500),
        ("damage", 2, 2500),
        ("cleaning", 1, 999),
    ]
    assert invoice["lines"][2]["notes"] == ["cracked housing", LONG_NOTE]
    assert invoice["subtotal_cents"] == 16000
    assert invoice["adjustments_cents"] == -1500
    assert invoice["tax_cents"] == 1600
    assert invoice["total_cents"] == 17600
    # Payment 5000 + writeoff 1000 - ordinary refund 500; the deposit and
    # its refund are custody and never applied.
    assert invoice["payments_applied_cents"] == 5500
    assert invoice["balance_due_cents"] == 12100
    assert invoice["ledger_balance_cents"] == 10500
    assert invoice["custody"] == {
        "deposit_held_cents": 70000,
        "deposit_refunded_cents": 20000,
        "deposit_applied_cents": 0,
        "deposit_remaining_cents": 50000,
        "deposit_over_refunded_cents": 0,
    }


def test_invoice_number_and_due_date_are_deterministic(store: Store) -> None:
    seed(store)
    first = build_invoice(store, 7, issued_at=ISSUED, payment_terms_days=30)
    second = build_invoice(store, 7, issued_at=ISSUED, payment_terms_days=30)
    assert first == second
    assert first["due_date"] == "2026-02-02T08:00:00Z"
    # No tax rate was entered, so none is invented: not set, not 0%.
    assert first["tax_percent"] is None and first["tax_cents"] is None
    assert first["tax_status"] == "not set"
    assert first["balance_due_cents"] == first["ledger_balance_cents"]


def test_tax_and_terms_have_no_silent_default(store: Store) -> None:
    seed(store)
    invoice = build_invoice(store, 7, issued_at=ISSUED)
    assert invoice["tax_percent"] is None
    assert invoice["tax_cents"] is None
    assert invoice["payment_terms_days"] is None
    assert invoice["due_date"] is None
    assert invoice["total_cents"] == invoice["subtotal_cents"]
    text = render_invoice_text(invoice)
    assert "Tax (not set" in text and "Tax (0%)" not in text
    assert "Due:    not set" in text
    assert "Tax (not set),,not set" in render_invoice_csv(invoice)
    # An entered 0% is the shop's own choice and reads as set.
    entered = build_invoice(store, 7, tax_percent=0, issued_at=ISSUED, payment_terms_days=0)
    assert entered["tax_cents"] == 0 and entered["tax_status"] == "set"


def test_tax_rounds_half_away_from_zero(store: Store) -> None:
    seed(store)
    seed_simple_rental(store, 8, [("rental", 105)])
    invoice = build_invoice(store, 8, tax_percent=10, issued_at=ISSUED)
    assert invoice["subtotal_cents"] == 105
    assert invoice["tax_cents"] == 11
    assert invoice["total_cents"] == 116


def test_no_tax_on_negative_subtotal(store: Store) -> None:
    seed(store)
    seed_simple_rental(store, 9, [("rental", 1000), ("other", -2500)])
    invoice = build_invoice(store, 9, tax_percent=20, issued_at=ISSUED)
    assert invoice["subtotal_cents"] == -1500
    assert invoice["tax_cents"] == 0
    assert invoice["total_cents"] == -1500
    assert invoice["balance_due_cents"] == -1500
    # The credit line is shown, not hidden.
    assert [(line["kind"], line["amount_cents"]) for line in invoice["lines"]] == [
        ("rental", 1000),
        ("other", -2500),
    ]


def test_building_an_invoice_writes_nothing(store: Store) -> None:
    seed(store)

    def counts() -> dict[str, int]:
        return {
            table: int(store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")["n"])  # noqa: S608
            for table in ("charges", "payments", "audit_log")
        }

    before = counts()
    build_invoice(store, 7, tax_percent=10, issued_at=ISSUED)
    assert counts() == before


def test_unknown_rental_and_bad_inputs_refused(store: Store) -> None:
    seed(store)
    with pytest.raises(NotFoundError):
        build_invoice(store, 404, issued_at=ISSUED)
    for bad_tax in (-1, 101, True, 2.5):
        with pytest.raises(ValidationError):
            build_invoice(store, 7, tax_percent=bad_tax, issued_at=ISSUED)  # type: ignore[arg-type]
    with pytest.raises(ValidationError) as excinfo:
        build_invoice(store, 7, issued_at=datetime(2026, 1, 10, 9, 30))
    assert excinfo.value.code == "bad_time"
    with pytest.raises(ValidationError):
        build_invoice(store, 7, issued_at=ISSUED, payment_terms_days=-1)


def test_render_text_exact_rows_and_wrapped_notes(store: Store) -> None:
    seed(store)
    text = render_invoice_text(build_invoice(store, 7, tax_percent=10, issued_at=ISSUED))
    lines = text.splitlines()

    assert lines[0] == "INVOICE"
    assert "Number: INV-2026-000007" in lines
    assert "  Acme Builders (ACME)" in lines
    assert "  North depot (NORTH)" in lines
    assert "  GEN-1  Generator" in lines
    # Amount rows are exactly 72 wide with the money right-aligned.
    for label, amount in [
        ("Rental", "100.01"),
        ("Damage", "25.00"),
        ("Subtotal", "160.00"),
        ("Tax (10%)", "16.00"),
        ("Total", "176.00"),
        ("Payments applied", "-55.00"),
        ("Balance due", "121.00"),
        ("  Deposit held", "700.00"),
        ("  Deposit refunded", "-200.00"),
        ("  Deposit remaining", "500.00"),
    ]:
        row = f"{label:<56}{amount:>16}"
        assert len(row) == 72
        assert row in lines
    # The long adjustment note wraps inside the width, indented.
    assert all(len(line) <= 72 for line in lines)
    note_lines = [line for line in lines if "insurer settlement" in line or "at return" in line]
    assert note_lines
    assert all(line.startswith("    ") for line in note_lines)
    assert text.endswith("\n")


def test_render_csv_parse_back(store: Store) -> None:
    seed(store)
    text = render_invoice_csv(build_invoice(store, 7, tax_percent=10, issued_at=ISSUED))
    rows = list(csv.DictReader(io.StringIO(text)))

    assert [(row["section"], row["kind"], int(row["amount_cents"])) for row in rows] == [
        ("charge", "rental", 10001),
        ("charge", "late", 2500),
        ("charge", "damage", 2500),
        ("charge", "cleaning", 999),
        ("total", "subtotal", 16000),
        ("total", "tax", 1600),
        ("total", "total", 17600),
        ("total", "payments_applied", -5500),
        ("total", "balance_due", 12100),
        ("custody", "deposit_held", 70000),
        ("custody", "deposit_refunded", -20000),
        ("custody", "deposit_remaining", 50000),
    ]
    assert rows[0]["amount"] == "100.01"
    assert rows[8]["amount"] == "121.00"


def test_renderers_refuse_malformed_invoice() -> None:
    with pytest.raises(ValidationError) as excinfo:
        render_invoice_text({"invoice_number": "INV-2026-000001"})
    assert excinfo.value.code == "bad_invoice"
    with pytest.raises(ValidationError):
        render_invoice_csv({})


def test_invoice_huge_rental_id_is_a_typed_error(store: Store) -> None:
    seed(store)
    with pytest.raises(ValidationError) as excinfo:
        build_invoice(store, 10**30, issued_at=ISSUED)
    assert excinfo.value.code == "bad_int"


def test_invoice_falsy_issued_at_is_refused_not_defaulted(store: Store) -> None:
    seed(store)
    for falsy in (0, "", False):
        with pytest.raises(ValidationError) as excinfo:
            build_invoice(store, 7, issued_at=falsy)  # type: ignore[arg-type]
        assert excinfo.value.code == "bad_time"


def test_invoice_broken_tzinfo_issued_at_is_refused_typed(store: Store) -> None:
    seed(store)

    class TextOffsetTz(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta:
            return "UTC"  # type: ignore[return-value]

    for zone in (OffsetlessTz(), BrokenTz(), WideTz(), TextOffsetTz()):
        moment = datetime(2026, 1, 10, 9, 30, tzinfo=zone)
        with pytest.raises(ValidationError) as excinfo:
            build_invoice(store, 7, issued_at=moment)
        assert excinfo.value.code == "bad_time"
    # Instants whose UTC equivalent leaves the representable range.
    for moment in (
        datetime(9999, 12, 31, 23, 0, tzinfo=timezone(timedelta(hours=-14))),
        datetime(1, 1, 1, 1, 0, tzinfo=timezone(timedelta(hours=14))),
    ):
        with pytest.raises(ValidationError) as excinfo:
            build_invoice(store, 7, issued_at=moment)
        assert excinfo.value.code == "bad_time"


def test_invoice_fractional_issued_at_is_refused_not_truncated(store: Store) -> None:
    seed(store)
    fractional = datetime(2026, 1, 10, 9, 30, 0, 500000, tzinfo=timezone.utc)
    with pytest.raises(ValidationError) as excinfo:
        build_invoice(store, 7, issued_at=fractional)
    assert excinfo.value.code == "bad_time"


def test_invoice_due_date_past_last_representable_day_is_typed(store: Store) -> None:
    seed(store)
    with store.transaction() as conn:
        conn.execute("UPDATE rentals SET due_at = '9999-12-31T08:00:00Z' WHERE id = 7")
    # Zero terms still lands exactly on the last representable day.
    assert build_invoice(store, 7, issued_at=ISSUED, payment_terms_days=0)["due_date"] == (
        "9999-12-31T08:00:00Z"
    )
    with pytest.raises(ValidationError) as excinfo:
        build_invoice(store, 7, issued_at=ISSUED, payment_terms_days=14)
    assert excinfo.value.code == "bad_time"


def test_renderers_refuse_malformed_nested_invoice(store: Store) -> None:
    seed(store)
    invoice = build_invoice(store, 7, issued_at=ISSUED)
    for mutate in (
        lambda doc: doc.update(customer={}),
        lambda doc: doc.update(lines=[{"kind": "rental"}]),
        lambda doc: doc.update(custody={"deposit_held_cents": 1}),
        lambda doc: doc.update(subtotal_cents="160.00"),
        lambda doc: doc.update(depots=[{"code": "NORTH"}]),
        lambda doc: doc.update(assets="GEN-1"),
    ):
        broken = dict(invoice)
        mutate(broken)
        with pytest.raises(ValidationError) as excinfo:
            render_invoice_text(broken)
        assert excinfo.value.code == "bad_invoice"
        with pytest.raises(ValidationError) as excinfo:
            render_invoice_csv(broken)
        assert excinfo.value.code == "bad_invoice"


def test_render_text_customer_name_cannot_forge_invoice_rows(store: Store) -> None:
    seed(store)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE customers SET name = ? WHERE id = 1",
            ("Acme\nBalance due                                           0.00",),
        )
    text = render_invoice_text(build_invoice(store, 7, tax_percent=10, issued_at=ISSUED))
    assert "Balance due                                           0.00" not in text.splitlines()
    # The real balance row is still there exactly once, amount-aligned.
    assert text.count(f"{'Balance due':<56}{'121.00':>16}") == 1


def test_render_csv_neutralises_formula_injection(store: Store) -> None:
    seed(store)
    invoice = build_invoice(store, 7, issued_at=ISSUED)
    invoice["lines"][0]["label"] = "=2+5+cmd|' /C calc'!A0"
    rows = list(csv.DictReader(io.StringIO(render_invoice_csv(invoice))))
    assert rows[0]["description"] == "'=2+5+cmd|' /C calc'!A0"


def test_renderers_refuse_absurd_integer_figures(store: Store) -> None:
    seed(store)
    absurd = 10**5000
    for mutate in (
        lambda inv: inv.__setitem__("subtotal_cents", absurd),
        lambda inv: inv.__setitem__("tax_percent", absurd),
        lambda inv: inv["lines"][0].__setitem__("amount_cents", -absurd),
        lambda inv: inv["custody"].__setitem__("deposit_held_cents", absurd),
    ):
        invoice = build_invoice(store, 7, issued_at=ISSUED)
        mutate(invoice)
        with pytest.raises(ValidationError) as caught:
            render_invoice_text(invoice)
        assert caught.value.code == "bad_invoice"
        with pytest.raises(ValidationError) as caught:
            render_invoice_csv(invoice)
        assert caught.value.code == "bad_invoice"


def test_render_text_strips_terminal_control_sequences(store: Store) -> None:
    seed(store)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE customers SET name = ? WHERE id = 1",
            ("Acme\x1b[2J\x07Builders",),
        )
    text = render_invoice_text(build_invoice(store, 7, issued_at=ISSUED))
    assert "\x1b" not in text
    assert "\x07" not in text
    assert "Acme" in text and "Builders" in text
