"""Billing scenarios end to end through the CLI, exact cents throughout.

Three stories a counter actually lives: a seasonal quote that is sent,
chased and converted (with the booked total honestly differing from the
sent one), a customer who sails past their credit limit once the deposit
custody stops masking the balance and gets held by credit control, and
a hire settled from the deposit with an invoice that keeps custody and
tax apart from the balance.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    checkout_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    pay_rental_cli,
    record_quote_cli,
    refund_deposit_cli,
    return_rental_cli,
    seed_cli,
    write_json_file,
)
from conftest import cli_ok as ok
from conftest import run_cli_json as run_json


def seed(
    db: str,
    capsys: pytest.CaptureFixture[str],
    *,
    daily_rate: str,
    deposit: str,
    credit_limit: str,
) -> None:
    seed_cli(
        db,
        capsys,
        category=("PLANT", "Plant"),
        assets=(("GEN-1", "Generator", daily_rate, deposit, "5000.00"),),
        customer=("ACME", "Acme Builders"),
        credit_limit=credit_limit,
    )


def test_seasonal_quote_sent_and_converted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys, daily_rate="100.00", deposit="500.00", credit_limit="10000.00")
    calendar = write_json_file(
        tmp_path / "seasons.json",
        {
            "seasons": [
                {
                    "name": "peak",
                    "starts_on": "2026-07-01",
                    "ends_on": "2026-08-01",
                    "percent": 25,
                }
            ]
        },
    )

    validated = ok(db, capsys, "seasonal", "validate", "--calendar-file", calendar)
    assert validated["season_count"] == 1
    code, season = run_json(db, capsys, "seasonal", "on", "2026-07-15", "--calendar-file", calendar)
    assert code == 0 and season["name"] == "peak" and season["percent"] == 25
    code, season = run_json(db, capsys, "seasonal", "on", "2026-06-15", "--calendar-file", calendar)
    assert code == 1 and season is None

    # Four billable days from 29 June: two standard, two at peak +25%.
    preview = ok(
        db,
        capsys,
        "seasonal",
        "preview",
        "ACME",
        "GEN-1",
        "--from",
        "2026-06-29T09:00:00Z",
        "--to",
        "2026-07-03T09:00:00Z",
        "--calendar-file",
        calendar,
    )
    assert preview["days"] == 4
    assert preview["season_days"] == 2 and preview["standard_days"] == 2
    assert preview["standard_rental_cents"] == 40_000
    assert preview["seasonal_rental_cents"] == 45_000
    assert preview["difference_cents"] == 5_000
    assert preview["deposit_cents"] == 50_000
    assert preview["seasonal_upfront_cents"] == 95_000
    assert [day["season"] for day in preview["day_breakdown"]] == [
        None,
        None,
        "peak",
        "peak",
    ]

    # Send the seasonal total, then book the same window. The plain
    # reservation quotes standard rates, so the conversion honestly
    # reports booked 400.00 against sent 450.00.
    sent = record_quote_cli(
        db,
        capsys,
        "ACME",
        "GEN-1",
        "2026-06-29T09:00:00Z",
        "2026-07-03T09:00:00Z",
        total="450.00",
        sent_at="2026-06-20T09:00:00Z",
    )
    assert sent["total_cents"] == 45_000
    assert sent["valid_until"] is None  # no validity period entered

    reservation = create_reservation_cli(
        db, capsys, "ACME", "2026-06-29T09:00:00Z", "2026-07-03T09:00:00Z", "GEN-1"
    )
    assert reservation["quoted_cents"] == 40_000
    confirm_reservation_cli(db, capsys, str(reservation["id"]))

    # A second quote the customer declines, so the rate is one of two.
    declined = record_quote_cli(
        db,
        capsys,
        "ACME",
        "GEN-1",
        "2026-08-10T09:00:00Z",
        "2026-08-12T09:00:00Z",
        total="200.00",
        sent_at="2026-06-21T09:00:00Z",
    )
    ok(
        db,
        capsys,
        "quote-followup",
        "lost",
        str(declined["id"]),
        "--reason",
        "went with a competitor",
    )

    summary = ok(db, capsys, "quote-followup", "summary", "--customer", "ACME")
    assert summary["quote_count"] == 2
    assert summary["quoted_cents"] == 65_000
    assert summary["converted_count"] == 1
    assert summary["booked_cents"] == 40_000
    assert summary["difference_cents"] == -5_000
    assert summary["conversion_rate_percent"] == 50.0
    assert summary["by_status"]["lost"] == {"count": 1, "total_cents": 20_000}


def test_credit_control_holds_over_limit_customer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys, daily_rate="200.00", deposit="150.00", credit_limit="300.00")
    reservation = create_reservation_cli(
        db, capsys, "ACME", "2026-03-02T09:00:00Z", "2026-03-04T09:00:00Z", "GEN-1"
    )
    assert reservation["quoted_cents"] == 40_000
    confirm_reservation_cli(db, capsys, str(reservation["id"]))

    # Without a deposit the projection is 400.00 against a 300.00 limit.
    code, refused = run_json(
        db,
        capsys,
        "rental",
        "checkout",
        str(reservation["id"]),
        "--at",
        "2026-03-02T09:00:00Z",
    )
    assert code == 1 and refused["error"] == "credit_limit"

    # The 150.00 deposit in hand brings the projection to 250.00.
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-03-02T09:00:00Z", deposit_held="150.00"
    )
    return_rental_cli(db, capsys, str(rental["id"]), at="2026-03-04T09:00:00Z")
    balance = customer_balance_cli(db, capsys, "ACME")
    assert balance["balance_cents"] == 40_000

    # Thirty-one days past due: over the limit by 100.00 and overdue
    # beyond the 30-day threshold, so a hold is recommended (exit 1).
    code, report = run_json(
        db,
        capsys,
        "credit-control",
        "report",
        "--at",
        "2026-04-04T09:00:00Z",
        "--threshold-days",
        "30",
    )
    assert code == 1
    assert report["over_limit"] == ["ACME"]
    assert report["recommended_holds"] == [
        {
            "customer_code": "ACME",
            "reasons": ["over_credit_limit", "overdue_beyond_threshold"],
            "balance_cents": 40_000,
            "over_by_cents": 10_000,
            "oldest_due_at": "2026-03-04T09:00:00Z",
            "oldest_age_days": 31,
        }
    ]
    assert report["totals"]["balance_cents"] == 40_000
    assert report["totals"]["over_by_cents"] == 10_000

    applied = ok(
        db,
        capsys,
        "credit-control",
        "apply-holds",
        "--at",
        "2026-04-04T09:00:00Z",
        "--threshold-days",
        "30",
    )
    assert applied["held_count"] == 1
    assert ok(db, capsys, "customer", "show", "ACME")["blocked"] == 1

    # A second run holds nobody new; ACME is reported already blocked.
    applied = ok(
        db,
        capsys,
        "credit-control",
        "apply-holds",
        "--at",
        "2026-04-04T09:00:00Z",
        "--threshold-days",
        "30",
    )
    assert applied["held_count"] == 0
    assert applied["already_blocked"] == ["ACME"]

    # Paying in full does not lift the hold by itself.
    pay_rental_cli(db, capsys, "ACME", str(rental["id"]), "400.00", "card")
    assert customer_balance_cli(db, capsys, "ACME")["balance_cents"] == 0
    assert ok(db, capsys, "customer", "show", "ACME")["blocked"] == 1
    ok(db, capsys, "customer", "unblock", "ACME")
    assert ok(db, capsys, "customer", "show", "ACME")["blocked"] == 0


def test_deposit_settlement_and_invoice(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed(db, capsys, daily_rate="25.00", deposit="100.00", credit_limit="500.00")
    reservation = create_reservation_cli(
        db, capsys, "ACME", "2026-01-05T09:00:00Z", "2026-01-07T09:00:00Z", "GEN-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-01-05T09:00:00Z", deposit_held="100.00"
    )
    # One late day plus damage and cleaning: 50 + 25 + 15 + 5 = 95.00.
    returned = return_rental_cli(
        db,
        capsys,
        str(rental["id"]),
        at="2026-01-08T10:00:00Z",
        damage="15.00",
        cleaning="5.00",
    )
    assert returned["late_days"] == 1

    pay_rental_cli(db, capsys, "ACME", str(rental["id"]), "60.00", "card")
    assert customer_balance_cli(db, capsys, "ACME")["balance_cents"] == 3_500
    pay_rental_cli(
        db,
        capsys,
        "ACME",
        str(rental["id"]),
        "35.00",
        "deposit",
        note="Deposit retained against balance",
    )
    refund_deposit_cli(db, capsys, str(rental["id"]), "65.00", method="card")

    statement = ok(db, capsys, "rental", "show", str(rental["id"]))
    assert statement["charges_cents"] == 9_500
    assert statement["payments_cents"] == 9_500
    assert statement["balance_cents"] == 0
    assert statement["deposit_held_cents"] == 10_000
    assert statement["deposit_refunded_cents"] == 6_500

    invoice = ok(
        db,
        capsys,
        "invoice",
        "show",
        str(rental["id"]),
        "--tax-percent",
        "10",
        "--at",
        "2026-01-09T09:00:00Z",
    )
    assert invoice["subtotal_cents"] == 9_500
    assert invoice["tax_cents"] == 950
    assert invoice["total_cents"] == 10_450
    assert invoice["payments_applied_cents"] == 9_500
    assert invoice["balance_due_cents"] == 950
