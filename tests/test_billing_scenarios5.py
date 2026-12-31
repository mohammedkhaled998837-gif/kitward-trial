"""Fifth billing scenario suite, end to end through the CLI.

Three stories the earlier suites do not cover: discount
effectiveness comparing a full-price booking with a shallow
discount; payment risk scoring a part-paid balance against its
credit limit; and the working-capital report explaining a month's
movement from its recorded flows, beside category profitability
on the same hire.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import (
    Capsys,
    checkout_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    seed_cli,
    turnaround_ready_cli,
)

YEAR = ("--from", "2026-01-01T00:00:00Z", "--to", "2027-01-01T00:00:00Z")


def test_discount_effectiveness_compares_full_and_shallow(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys)

    # Full price: two days at 25.00 is 50.00, returned and paid.
    _, full_rental = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(full_rental), at="2026-12-04T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-1", str(full_rental), "50.00", "card")
    refund_deposit_cli(db, capsys, str(full_rental), "100.00")
    # Returned kit sits in turnaround until marked ready; the next
    # hire cannot confirm or check out before that (README depot control).
    turnaround_ready_cli(db, capsys, "DRILL-1", at="2026-12-04T10:00:00Z")

    # Shallow: the same hire a week later with a 10% customer
    # discount quotes 45.00 against the same 50.00 list.
    reservation = create_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-09T09:00:00Z",
        "2026-12-11T09:00:00Z",
        "DRILL-1",
        customer_discount_percent="10",
    )
    assert reservation["quoted_cents"] == 4_500
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-12-09T09:00:00Z", deposit_held="100.00"
    )
    return_rental_cli(db, capsys, str(rental["id"]), at="2026-12-11T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-1", str(rental["id"]), "45.00", "card")
    refund_deposit_cli(db, capsys, str(rental["id"]), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # The cohort is bookings created in 2026: list 100.00, quoted
    # 95.00, so 5.00 given away, a 5% median depth across the two.
    # Both converted, completed and collected in full; realized
    # rental charges are the quoted 95.00, 95% of list.
    report = report_cli(db, capsys, "discount-effectiveness", *YEAR)
    totals = report["totals"]
    assert totals["reservations"] == 2
    assert totals["list_cents"] == 10_000
    assert totals["quoted_cents"] == 9_500
    assert totals["discount_cents"] == 500
    assert totals["gross_discount_cents"] == 500
    assert totals["gross_uplift_cents"] == 0
    assert totals["median_discount_percent"] == 5.0
    assert totals["discount_percent"] == 5.0
    assert totals["conversion_percent"] == 100.0
    assert totals["completion_percent"] == 100.0
    assert totals["realized_cents"] == 9_500
    assert totals["realized_percent_of_list"] == 95.0
    assert totals["realized_per_line_day_cents"] == 2_375.0
    assert totals["return_on_discount_percent"] == 1_900.0
    assert totals["collection_percent"] == 100.0
    assert totals["outstanding_cents"] == 0
    assert totals["band_counts"]["none"] == 1
    assert totals["band_counts"]["shallow"] == 1

    # Discounted yield is 22.50 a line-day against 25.00 at full
    # price, exactly 2.50 less; conversion and collection match.
    # One shallow booking is below the assessment floor, so the
    # band is honestly insufficient_data, not a verdict.
    comparison = report["comparison"]
    assert comparison["conversion_difference_points"] == 0.0
    assert comparison["collection_difference_points"] == 0.0
    assert comparison["realized_per_line_day_difference_cents"] == -250.0
    shallow = next(row for row in report["bands"] if row["band"] == "shallow")
    assert shallow["assessment"] == "insufficient_data"
    assert report["reasons"] == ["discounted_yield_below_undiscounted"]


def test_payment_risk_scores_part_paid_balance(
    db: str, capsys: Capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Registration and payment rows stamp the recording clock, so
    # pin it to checkout day: judged at --at 2026-12-02 the report
    # must see the customer and the part payment, with the open
    # lot exactly zero days old.
    def checkout_day() -> datetime:
        return datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)

    monkeypatch.setattr("kitward.store.utc_now", checkout_day)
    monkeypatch.setattr("kitward.ledger_rows.utc_now", checkout_day)
    seed_cli(db, capsys, credit_limit="100.00")

    # A 50.00 hire, 20.00 paid, deposit back whole: 30.00 owed
    # against a 100.00 limit, custody settled separately.
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(rental_id), at="2026-12-04T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "20.00", "card")
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 3_000

    # Judged at checkout on 2026-12-02, the lot is current, so
    # arrears age and overdue share score nothing. Exposure is 30
    # of the 100 limit: 7.5 of 25. Settlement speed: 20 of 50
    # billed paid in cash, so 60% unpaid scores 12 of 20. Total
    # 19.5, the watch band, and expected loss is 19.5% of the
    # 30.00 owed: 5.85.
    report = report_cli(db, capsys, "customer-payment-risk", "--at", "2026-12-02T09:00:00Z")
    (row,) = report["customers"]
    assert row["customer_code"] == "CUST-1"
    assert row["band"] == "watch"
    assert row["risk_score"] == 19.5
    assert row["components"] == {
        "arrears_age": 0.0,
        "exposure": 7.5,
        "settlement_speed": 12.0,
        "writeoff_history": 0.0,
        "overdue_share": 0.0,
    }
    assert row["balance_cents"] == 3_000
    assert row["gross_billed_cents"] == 5_000
    assert row["oldest_age_days"] == 0
    assert row["overdue_cents"] == 0
    assert row["deposit_custody_cents"] == 0
    assert row["expected_loss_cents"] == 585
    assert row["reasons"] == ["slow_settlement", "balance_outstanding"]

    totals = report["totals"]
    assert totals["rated_count"] == 1
    assert totals["gross_billed_cents"] == 5_000
    assert totals["balance_owed_cents"] == 3_000
    assert totals["overdue_cents"] == 0
    assert totals["expected_loss_cents"] == 585
    assert totals["watchlist_count"] == 0
    assert report["watchlist"] == []

    # Thirty days later the age has moved: arrears age scores
    # 30 x 30/90 = 10, so the total is 7.5 + 12 + 30x30/90 =
    # 29.5, still the watch band, and expected loss is 29.5% of
    # the 30.00 owed: 8.85. Exactly thirty days old is not yet
    # overdue, so the overdue share still scores nothing.
    later = report_cli(db, capsys, "customer-payment-risk", "--at", "2027-01-01T09:00:00Z")
    (later_row,) = later["customers"]
    assert later_row["customer_code"] == "CUST-1"
    assert later_row["band"] == "watch"
    assert later_row["risk_score"] == 29.5
    assert later_row["components"] == {
        "arrears_age": 10.0,
        "exposure": 7.5,
        "settlement_speed": 12.0,
        "writeoff_history": 0.0,
        "overdue_share": 0.0,
    }
    assert later_row["balance_cents"] == 3_000
    assert later_row["oldest_age_days"] == 30
    assert later_row["overdue_cents"] == 0
    assert later_row["expected_loss_cents"] == 885


def test_working_capital_report_explains_the_month(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, credit_limit="100.00")

    # The same part-paid December hire: 50.00 billed, 20.00 cash,
    # 100.00 deposit taken at checkout and refunded whole.
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    return_rental_cli(db, capsys, str(rental_id), at="2026-12-04T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-1", str(rental_id), "20.00", "card")
    refund_deposit_cli(db, capsys, str(rental_id), "100.00")

    # October and November close empty. December closes with
    # 30.00 of receivables and no custody, so net working capital
    # moves 0.00 to 30.00, and the flows explain it exactly:
    # billed 50.00 less settlements 20.00, less deposits taken
    # 100.00, plus deposit refunds 100.00, is 30.00.
    # The month-end position from report working-capital, its
    # December flows from report cash-flow: the same hand numbers.
    report = report_cli(
        db,
        capsys,
        "working-capital",
        "--at",
        "2026-12-31T23:59:59Z",
        "--months",
        "3",
        "--trailing-days",
        "31",
    )
    points = {point["as_of"][:7]: point for point in report["trend"]}
    assert points["2026-10"]["net_working_capital_cents"] == 0
    assert points["2026-11"]["net_working_capital_cents"] == 0
    december = points["2026-12"]
    assert december["receivables_cents"] == 3_000
    assert december["deposit_custody_held_cents"] == 0
    assert december["net_working_capital_cents"] == 3_000
    assert december["change_cents"] == 3_000

    flows = report_cli(
        db,
        capsys,
        "cash-flow",
        "--from",
        "2026-12-01T00:00:00Z",
        "--to",
        "2027-01-01T00:00:00Z",
    )["totals"]
    assert flows["billed_net_cents"] == 5_000
    assert flows["payments_in_cents"] == 2_000
    assert flows["deposits_in_cents"] == 10_000
    assert flows["deposit_refunds_out_cents"] == 10_000
    # Billed less settlements, less deposits taken, plus deposit
    # refunds explains December's whole 30.00 movement.
    explained = (
        flows["billed_net_cents"]
        - flows["payments_in_cents"]
        - flows["deposits_in_cents"]
        + flows["deposit_refunds_out_cents"]
    )
    assert explained == 3_000
    assert december["change_cents"] - explained == 0
    assert flows["collection_percent"] == 40.0
    assert report["totals"]["days_sales_outstanding"] == 18.6

    totals = report["totals"]
    assert points["2026-10"]["net_working_capital_cents"] == 0
    assert totals["net_working_capital_cents"] == 3_000
    assert (
        totals["net_working_capital_cents"] - points["2026-10"]["net_working_capital_cents"]
        == 3_000
    )
    assert totals["trailing_billed_net_cents"] == 5_000
    assert totals["receivables_cents"] == 3_000

    # Category profitability reads the same hire by recording
    # instant: 50.00 of net revenue in TOOLS, no maintenance or
    # write-offs, capital the drill's 450.00 replacement value.
    # Profit is net less modelled depreciation, exactly.
    profit = report_cli(db, capsys, "category-profitability", *YEAR)
    (tools,) = [row for row in profit["categories"] if row["category_code"] == "TOOLS"]
    assert tools["gross_revenue_cents"] == 5_000
    assert tools["credits_cents"] == 0
    assert tools["net_revenue_cents"] == 5_000
    assert tools["maintenance_cents"] == 0
    assert tools["writeoff_cents"] == 0
    assert tools["capital_cents"] == 45_000
    assert tools["booked_days"] == 2.0
    assert tools["profit_cents"] == 5_000 - tools["depreciation_cents"]
    assert profit["totals"]["net_revenue_cents"] == 5_000
    assert profit["totals"]["profit_cents"] == tools["profit_cents"]
