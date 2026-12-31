from __future__ import annotations

import csv
import io
from datetime import datetime

import pytest

from conftest import UTC, assert_validation_refusals, insert_customer, raises_code
from kitward.errors import ValidationError
from kitward.render import render_csv
from kitward.reports import revenue
from kitward.store import Store
from kitward.tax_reports import monthly_breakdown, tax_csv_rows, tax_summary

START = "2026-01-01T00:00:00Z"
END = "2026-04-01T00:00:00Z"


def seed(store: Store) -> None:
    """One customer and rental; charges and payments added per test."""
    customer_id = insert_customer(store, "CUST-1")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (1, ?, ?, ?, 'fulfilled', ?)",
            (customer_id, START, "2026-01-05T00:00:00Z", START),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (1, 1, ?, ?, 'returned', ?)",
            (START, "2026-01-05T00:00:00Z", START),
        )


def add_charge(store: Store, kind: str, amount_cents: int, created_at: str) -> None:
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (1, ?, ?, ?)",
        (kind, amount_cents, created_at),
    )


def add_payment(
    store: Store, kind: str, amount_cents: int, created_at: str, note: str = ""
) -> None:
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, created_at) "
        "VALUES (1, 1, ?, ?, ?, ?)",
        (kind, amount_cents, note, created_at),
    )


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed(store)
    # January: every taxable kind, a non-taxable kind, and adjustments.
    # The rental charge sits exactly on the window start and counts.
    add_charge(store, "rental", 100000, START)
    add_charge(store, "late", 5000, "2026-01-10T09:00:00Z")
    add_charge(store, "damage", 2500, "2026-01-10T09:00:00Z")
    add_charge(store, "cleaning", 999, "2026-01-10T09:00:00Z")
    add_charge(store, "delivery", 2000, "2026-01-10T09:00:00Z")
    add_charge(store, "other", 7000, "2026-01-10T09:00:00Z")
    add_charge(store, "rental", -10000, "2026-01-20T09:00:00Z")
    add_charge(store, "delivery", -2000, "2026-01-20T09:00:00Z")
    add_charge(store, "other", -1000, "2026-01-20T09:00:00Z")
    # February.
    add_charge(store, "rental", 33333, "2026-02-03T09:00:00Z")
    add_charge(store, "cleaning", 1, "2026-02-03T09:00:00Z")
    # Outside the half-open window on both sides.
    add_charge(store, "rental", 888888, "2025-12-31T23:59:59Z")
    add_charge(store, "rental", 999999, END)
    # January payments, including deposit custody with a capitalised
    # marker note, which the ledger still treats as a deposit refund.
    add_payment(store, "payment", 50000, "2026-01-15T09:00:00Z")
    add_payment(store, "payment", 2500, "2026-01-16T09:00:00Z")
    add_payment(store, "refund", 1000, "2026-01-17T09:00:00Z")
    add_payment(store, "writeoff", 3000, "2026-01-18T09:00:00Z")
    add_payment(store, "deposit", 70000, START)
    add_payment(store, "refund", 20000, "2026-01-19T09:00:00Z", note="Deposit refund: partial")
    # February payments, plus one exactly on the window end.
    add_payment(store, "payment", 10000, "2026-02-10T09:00:00Z")
    add_payment(store, "refund", 500, "2026-02-11T09:00:00Z")
    add_payment(store, "payment", 777777, END)
    return store


def test_tax_summary_exact_figures(seeded: Store) -> None:
    summary = tax_summary(seeded, START, END, 10)
    assert summary["starts_at"] == START
    assert summary["ends_at"] == END
    assert summary["tax_percent"] == 10
    # Gross taxable 110499 (Jan) + 33334 (Feb); taxable adjustments
    # -12000; base 131833; tax is 10% of that, 13183.3 rounded down.
    assert summary["gross_taxable_cents"] == 143833
    assert summary["taxable_adjustments_cents"] == -12000
    assert summary["net_taxable_cents"] == 131833
    assert summary["taxable_base_cents"] == 131833
    assert summary["tax_cents"] == 13183
    assert summary["non_taxable_cents"] == 6000
    assert summary["charges_total_cents"] == 137833
    assert summary["gross_charges_cents"] == 150833
    assert summary["adjustments_cents"] == -13000
    assert summary["charge_count"] == 11
    assert summary["total_with_tax_cents"] == 151016
    # Payments: custody money never enters cash received or refunds.
    assert summary["payments_received_cents"] == 62500
    assert summary["payment_count"] == 3
    assert summary["refunds_cents"] == 1500
    assert summary["refund_count"] == 2
    assert summary["writeoffs_cents"] == 3000
    assert summary["writeoff_count"] == 1
    assert summary["net_cash_received_cents"] == 61000
    assert summary["deposits_received_cents"] == 70000
    assert summary["deposit_refunds_cents"] == 20000


def test_by_kind_zero_filled_and_split(seeded: Store) -> None:
    summary = tax_summary(seeded, START, END, 10)
    assert summary["by_kind"] == [
        {
            "kind": "rental",
            "taxable": True,
            "gross_cents": 133333,
            "adjustments_cents": -10000,
            "total_cents": 123333,
            "charge_count": 3,
        },
        {
            "kind": "late",
            "taxable": True,
            "gross_cents": 5000,
            "adjustments_cents": 0,
            "total_cents": 5000,
            "charge_count": 1,
        },
        {
            "kind": "damage",
            "taxable": True,
            "gross_cents": 2500,
            "adjustments_cents": 0,
            "total_cents": 2500,
            "charge_count": 1,
        },
        {
            "kind": "cleaning",
            "taxable": True,
            "gross_cents": 1000,
            "adjustments_cents": 0,
            "total_cents": 1000,
            "charge_count": 2,
        },
        {
            "kind": "delivery",
            "taxable": True,
            "gross_cents": 2000,
            "adjustments_cents": -2000,
            "total_cents": 0,
            "charge_count": 2,
        },
        {
            "kind": "other",
            "taxable": False,
            "gross_cents": 7000,
            "adjustments_cents": -1000,
            "total_cents": 6000,
            "charge_count": 2,
        },
    ]


def test_reconciles_with_revenue_report(seeded: Store) -> None:
    summary = tax_summary(seeded, START, END, 10)
    report = revenue(seeded, START, END)
    assert summary["charges_total_cents"] == report["total_cents"]
    assert summary["charge_count"] == report["charge_count"]
    revenue_by_kind = {row["kind"]: row for row in report["by_kind"]}
    for kind_row in summary["by_kind"]:
        assert kind_row["total_cents"] == revenue_by_kind[kind_row["kind"]]["total_cents"]
        assert kind_row["charge_count"] == revenue_by_kind[kind_row["kind"]]["charge_count"]


def test_monthly_breakdown_exact_and_sums_back(seeded: Store) -> None:
    months = monthly_breakdown(seeded, START, END, 10)
    assert [month["month"] for month in months] == ["2026-01", "2026-02", "2026-03"]
    january, february, march = months
    assert january["starts_at"] == START
    assert january["ends_at"] == "2026-02-01T00:00:00Z"
    assert january["charges_total_cents"] == 104499
    assert january["taxable_base_cents"] == 98499
    assert january["tax_cents"] == 9850  # 9849.9 rounded half away from zero
    assert january["payments_received_cents"] == 52500
    assert january["refunds_cents"] == 1000
    assert january["writeoffs_cents"] == 3000
    assert february["charges_total_cents"] == 33334
    assert february["taxable_base_cents"] == 33334
    assert february["tax_cents"] == 3333
    assert february["payments_received_cents"] == 10000
    # March is inside the window but quiet: present and zero-filled.
    assert march["charges_total_cents"] == 0
    assert march["taxable_base_cents"] == 0
    assert march["tax_cents"] == 0
    assert march["payments_received_cents"] == 0
    assert all(row["total_cents"] == 0 for row in march["by_kind"])
    summary = tax_summary(seeded, START, END, 10)
    assert summary["monthly_breakdown"] == months
    for key in (
        "charges_total_cents",
        "charge_count",
        "payments_received_cents",
        "refunds_cents",
        "writeoffs_cents",
        "deposits_received_cents",
        "deposit_refunds_cents",
    ):
        assert sum(month[key] for month in months) == summary[key]


def test_monthly_tax_rounding_can_differ_from_period_tax(store: Store) -> None:
    seed(store)
    # 5 cents of base in each month at 10%: each month rounds 0.5 up to
    # 1, while the whole period rounds 1.0 to 1. Neither is adjusted.
    add_charge(store, "rental", 5, "2026-01-15T09:00:00Z")
    add_charge(store, "rental", 5, "2026-02-15T09:00:00Z")
    summary = tax_summary(store, START, "2026-03-01T00:00:00Z", 10)
    assert summary["taxable_base_cents"] == 10
    assert summary["tax_cents"] == 1
    assert [month["tax_cents"] for month in summary["monthly_breakdown"]] == [1, 1]


def test_mid_month_window_clips_month_segments(seeded: Store) -> None:
    months = monthly_breakdown(seeded, "2026-01-15T12:00:00Z", "2026-02-15T12:00:00Z", 10)
    assert [month["month"] for month in months] == ["2026-01", "2026-02"]
    assert months[0]["starts_at"] == "2026-01-15T12:00:00Z"
    assert months[0]["ends_at"] == "2026-02-01T00:00:00Z"
    assert months[1]["starts_at"] == "2026-02-01T00:00:00Z"
    assert months[1]["ends_at"] == "2026-02-15T12:00:00Z"
    # January segment holds only the adjustments and later payments.
    assert months[0]["charges_total_cents"] == -13000
    assert months[0]["taxable_base_cents"] == 0
    assert months[0]["payments_received_cents"] == 2500
    assert months[1]["charges_total_cents"] == 33334


def test_adjustments_outweighing_taxable_charges_owe_no_tax(store: Store) -> None:
    seed(store)
    add_charge(store, "rental", 1000, "2026-01-10T09:00:00Z")
    add_charge(store, "rental", -1500, "2026-01-11T09:00:00Z")
    add_charge(store, "other", 2000, "2026-01-11T09:00:00Z")
    summary = tax_summary(store, START, "2026-02-01T00:00:00Z", 20)
    assert summary["net_taxable_cents"] == -500
    assert summary["taxable_base_cents"] == 0
    assert summary["tax_cents"] == 0
    assert summary["charges_total_cents"] == 1500
    assert summary["total_with_tax_cents"] == 1500


def test_empty_window_is_zero_filled(store: Store) -> None:
    summary = tax_summary(store, START, "2026-02-01T00:00:00Z", 10)
    assert summary["charges_total_cents"] == 0
    assert summary["charge_count"] == 0
    assert summary["taxable_base_cents"] == 0
    assert summary["tax_cents"] == 0
    assert summary["payments_received_cents"] == 0
    assert [row["kind"] for row in summary["by_kind"]] == [
        "rental",
        "late",
        "damage",
        "cleaning",
        "delivery",
        "other",
    ]
    assert len(summary["monthly_breakdown"]) == 1


def test_csv_rows_and_rendering(seeded: Store) -> None:
    summary = tax_summary(seeded, START, END, 10)
    rows = summary["csv_rows"]
    assert rows == tax_csv_rows(summary)
    by_item = {(row["section"], row["item"]): row for row in rows}
    assert by_item[("charges", "rental")]["amount_cents"] == 123333
    assert by_item[("charges", "rental")]["count"] == 3
    assert by_item[("charges", "total")]["amount_cents"] == 137833
    assert by_item[("tax", "taxable_base")]["amount_cents"] == 131833
    assert by_item[("tax", "tax")]["amount_cents"] == 13183
    assert by_item[("payments", "net_cash_received")]["amount_cents"] == 61000
    assert by_item[("custody", "deposit_refunds")]["amount_cents"] == 20000
    assert by_item[("month:2026-01", "tax")]["amount_cents"] == 9850
    assert by_item[("month:2026-03", "charges_total")]["amount_cents"] == 0
    parsed = list(csv.DictReader(io.StringIO(render_csv(rows))))
    tax_row = next(row for row in parsed if row["section"] == "tax" and row["item"] == "tax")
    assert tax_row["amount_cents"] == "13183"
    assert tax_row["amount"] == "131.83"
    assert tax_row["count"] == ""


def test_accepts_aware_datetimes(seeded: Store) -> None:
    summary = tax_summary(
        seeded, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 4, 1, tzinfo=UTC), 10
    )
    assert summary["charges_total_cents"] == 137833


@pytest.mark.parametrize("tax_percent", [-1, 101, True, 10.0, "10"])
def test_bad_tax_percent_refused(seeded: Store, tax_percent: object) -> None:
    with raises_code(ValidationError, "bad_int", exit_status=2):
        tax_summary(seeded, START, END, tax_percent)  # type: ignore[arg-type]


def test_bad_window_and_naive_instants_refused(seeded: Store) -> None:
    assert_validation_refusals(
        ("bad_window", lambda: tax_summary(seeded, END, START, 10)),
        ("bad_window", lambda: tax_summary(seeded, START, START, 10)),
        ("bad_time", lambda: tax_summary(seeded, datetime(2026, 1, 1), END, 10)),
        ("bad_time", lambda: monthly_breakdown(seeded, "2026-01-01T00:00:00", END, 10)),
    )


def test_csv_rows_refuses_foreign_mapping() -> None:
    with raises_code(ValidationError, "bad_summary"):
        tax_csv_rows({"by_kind": []})


def test_differing_frozen_rates_named_tax_unchanged(store: Store) -> None:
    # Hand: Jan charges 300.00 (rental 1 frozen 10%) + 100.00 (rental 2
    # frozen 20%); report at single 10% models tax 40.00 either way,
    # and the note names both frozen rates. Feb has rental 1 only.
    seed(store)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "created_at) VALUES (2, 1, ?, ?, 'fulfilled', ?)",
            (START, "2026-01-05T00:00:00Z", START),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (2, 2, ?, ?, 'returned', ?)",
            (START, "2026-01-05T00:00:00Z", START),
        )
        conn.execute(
            "INSERT INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (1, 10, ?)",
            (START,),
        )
        conn.execute(
            "INSERT INTO rental_tax(rental_id, tax_percent, frozen_at) VALUES (2, 20, ?)",
            (START,),
        )
        conn.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
            "VALUES (2, 'rental', 10000, '2026-01-10T09:00:00Z')"
        )
    add_charge(store, "rental", 30000, "2026-01-10T09:00:00Z")
    add_charge(store, "rental", 5000, "2026-02-03T09:00:00Z")
    summary = tax_summary(store, START, "2026-03-01T00:00:00Z", 10)
    assert summary["tax_cents"] == 4500  # 10% of (30000 + 10000 + 5000)
    assert summary["rate_note"] is not None
    assert "10%" in summary["rate_note"] and "20%" in summary["rate_note"]
    january, february = summary["monthly_breakdown"]
    assert january["tax_cents"] == 4000
    assert january["rate_note"] == summary["rate_note"]
    assert february["tax_cents"] == 500
    assert february["rate_note"] is None
