"""Report scenarios end to end through the CLI, exact figures throughout.

Three stories: two customers whose money reports must agree to the cent
across revenue, tax, profitability, balances, aging and deposit custody;
a failed inspection that drops an asset's condition score; and a
fully booked week read back as utilization trend,
demand forecast and revenue forecast.

Charges and payments are stamped when they are recorded, so the money
window is deliberately wide: it contains every recording instant, and
the figures are the ledger's, whenever the test runs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    Capsys,
    confirm_reservation_cli,
    create_reservation_cli,
    hire_cli,
    refund_deposit_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
)
from conftest import cli_ok as ok

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "40.00", "200.00", "450.00"),
)
WIDE = ("--from", "2020-01-01T00:00:00Z", "--to", "2030-01-01T00:00:00Z")


def test_money_reports_agree_to_the_cent(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)
    ok(db, capsys, "customer", "add", "--code", "CUST-2", "--name", "Beta Sites")

    # CUST-1: two days at 100.00, one late day, cleaning and damage.
    # Charges 325.00, pays 125.00, 300.00 of the deposit still held.
    _, rental_one = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    returned = return_rental_cli(
        db, capsys, str(rental_one), at="2026-02-05T10:00:00Z", damage="20.00", cleaning="5.00"
    )
    assert returned["late_days"] == 1
    ok(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--rental",
        str(rental_one),
        "--amount",
        "125.00",
        "--method",
        "card",
        "--at",
        "2026-02-05T11:00:00Z",
    )
    refund_deposit_cli(db, capsys, str(rental_one), "200.00")

    # CUST-2: one day at 40.00 plus a 10.00 non-taxable charge, paid in
    # full, deposit refunded in full.
    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-02-02T09:00:00Z",
        "2026-02-03T09:00:00Z",
        "DRILL-1",
        deposit="200.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-02-03T09:00:00Z")
    ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_two),
        "--kind",
        "other",
        "--amount",
        "10.00",
        "--at",
        "2026-02-03T10:00:00Z",
        "--note",
        "Fuel top-up",
    )
    ok(
        db,
        capsys,
        "rental",
        "pay",
        "--customer",
        "CUST-2",
        "--rental",
        str(rental_two),
        "--amount",
        "50.00",
        "--method",
        "card",
        "--at",
        "2026-02-03T11:00:00Z",
    )
    refund_deposit_cli(db, capsys, str(rental_two), "200.00")

    # Revenue: 375.00 across six charges, both splits summing back.
    revenue = ok(db, capsys, "report", "revenue", *WIDE)
    assert revenue["total_cents"] == 37_500
    assert revenue["charge_count"] == 6
    assert {row["kind"]: row["total_cents"] for row in revenue["by_kind"]} == {
        "cleaning": 500,
        "damage": 2_000,
        "late": 10_000,
        "other": 1_000,
        "rental": 24_000,
    }
    assert revenue["by_depot"] == [{"depot_code": "MAIN", "total_cents": 37_500}]

    # Tax at 10% models the same charges; only the 10.00 other charge
    # is outside the base, and custody never enters income.
    tax = ok(db, capsys, "report", "tax", *WIDE, "--tax-percent", "10")
    assert tax["charges_total_cents"] == revenue["total_cents"]
    assert tax["charge_count"] == revenue["charge_count"]
    assert tax["non_taxable_cents"] == 1_000
    assert tax["taxable_base_cents"] == 36_500
    assert tax["tax_cents"] == 3_650
    assert tax["total_with_tax_cents"] == 41_150
    assert tax["payments_received_cents"] == 17_500
    assert tax["net_cash_received_cents"] == 17_500
    assert tax["deposits_received_cents"] == 70_000
    assert tax["deposit_refunds_cents"] == 40_000

    # Profitability ranks the same net cents revenue reported.
    profitability = ok(db, capsys, "report", "customer-profitability", *WIDE)
    assert profitability["totals"]["net_cents"] == revenue["total_cents"]
    assert profitability["totals"]["gross_revenue_cents"] == 37_500
    assert profitability["totals"]["credits_cents"] == 0
    assert profitability["totals"]["charge_count"] == 6
    first, second = profitability["customers"]
    assert first["customer_code"] == "CUST-1"
    assert first["rank"] == 1
    assert first["net_cents"] == 32_500
    assert first["net_share_percent"] == 86.67
    assert second["customer_code"] == "CUST-2"
    assert second["net_cents"] == 5_000

    # Balances are all-time: CUST-1 owes 200.00 with 300.00 held.
    balances = ok(db, capsys, "report", "balances")
    rows = {row["customer_code"]: row for row in balances}
    assert rows["CUST-1"]["charges_cents"] == 32_500
    assert rows["CUST-1"]["payments_cents"] == 12_500
    assert rows["CUST-1"]["balance_cents"] == 20_000
    assert rows["CUST-1"]["deposit_held_cents"] == 30_000
    assert rows["CUST-2"]["balance_cents"] == 0
    assert rows["CUST-2"]["deposit_held_cents"] == 0

    # Aging at 8 March counts only movements up to then, and each
    # charge ages from its own date when that is after the due date
    # (case 9): the unpaid 75.00 of the 200.00 rental charge due
    # 4 February is 32 days old, while the late, damage and cleaning
    # charges recorded 5 February (125.00) are 30 whole days old.
    aging = ok(db, capsys, "report", "aging", "--as-of", "2026-03-08T09:00:00Z")
    assert [row["customer_code"] for row in aging["customers"]] == ["CUST-1"]
    assert aging["customers"][0]["days_31_60_cents"] == 7_500
    assert aging["customers"][0]["days_1_30_cents"] == 12_500
    assert aging["totals"]["balance_cents"] == 20_000
    assert aging["totals"]["days_31_60_cents"] == 7_500
    assert aging["totals"]["days_1_30_cents"] == 12_500

    # Custody: 700.00 taken, 400.00 refunded, 300.00 awaiting refund
    # since the 5 February return — 30 whole days on 8 March.
    code, aging_deposits = run_cli_json(
        db, capsys, "report", "deposit-aging", "--at", "2026-03-08T09:00:00Z"
    )
    assert code == 1
    totals = aging_deposits["totals"]
    assert totals["deposit_held_cents"] == 70_000
    assert totals["refunded_cents"] == 40_000
    assert totals["remaining_cents"] == 30_000
    assert totals["awaiting_refund_count"] == 1
    assert totals["awaiting_refund_cents"] == 30_000
    assert totals["still_out_count"] == 0

    code, unrefunded = run_cli_json(
        db,
        capsys,
        "report",
        "unrefunded-deposits",
        "--at",
        "2026-03-08T09:00:00Z",
        "--min-days",
        "30",
    )
    assert code == 1
    assert unrefunded["count"] == 1
    assert unrefunded["total_cents"] == 30_000
    # One day stricter and the same deposit is not yet listed.
    code, unrefunded = run_cli_json(
        db,
        capsys,
        "report",
        "unrefunded-deposits",
        "--at",
        "2026-03-08T09:00:00Z",
        "--min-days",
        "31",
    )
    assert code == 0
    assert unrefunded["count"] == 0
    assert unrefunded["total_cents"] == 0


def test_failed_inspection_drops_condition_score(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)
    # Inspections are stamped when recorded, so judge condition from
    # tomorrow, when the failure is inside the trailing window.
    as_of = (datetime.now(timezone.utc) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # No inspection and no inspection photo: 100 - 15 - 5 = 80, fair.
    before = ok(db, capsys, "asset", "condition", "GEN-1", "--at", as_of)
    assert before["condition_score"] == 80.0
    assert before["band"] == "fair"
    assert before["deteriorating"] is False

    # A failure with 250.00 damage on a 5000.00 asset: latest fail 30,
    # failure share 15, damage twice its 5% share is 10, photos 5.
    ok(
        db,
        capsys,
        "inspection",
        "record",
        "--asset",
        "GEN-1",
        "--result",
        "fail",
        "--damage",
        "250.00",
        "--note",
        "Cracked casing",
    )
    after = ok(db, capsys, "asset", "condition", "GEN-1", "--at", as_of)
    assert after["condition_score"] == 40.0
    assert after["band"] == "critical"
    # Registered today, the asset did not exist at the comparison
    # instant 90 days earlier: no previous score is invented, and a
    # first score cannot read as deterioration.
    assert after["previous_score"] is None
    assert after["score_change"] is None
    assert after["deteriorating"] is False

    # The drill still has no evidence and stays at 80; the fleet
    # average is 60 and nothing is listed as deteriorating.
    code, report = run_cli_json(db, capsys, "report", "condition", "--at", as_of)
    assert code == 0
    assert report["average_score"] == 60.0
    assert report["by_band"] == {"good": 0, "fair": 1, "poor": 0, "critical": 1}
    assert report["deteriorating_count"] == 0
    code, listed = run_cli_json(db, capsys, "report", "deterioration", "--at", as_of)
    assert code == 0
    assert listed["deteriorating_count"] == 0
    assert listed["assets"] == []


def test_booked_week_reads_as_trend_and_forecasts(db: str, capsys: Capsys) -> None:
    seed_cli(db, capsys, assets=FLEET)

    # Both assets confirmed for the whole week of Monday 23 February.
    for asset in ("GEN-1", "DRILL-1"):
        reservation = create_reservation_cli(
            db, capsys, "CUST-1", "2026-02-23T00:00:00Z", "2026-03-02T00:00:00Z", asset
        )
        confirm_reservation_cli(db, capsys, str(reservation["id"]))

    # Utilization trend over two complete weeks: nothing, then the
    # whole fleet for the whole week — 100%, nothing idle.
    trend = ok(
        db, capsys, "report", "utilization-trend", "--at", "2026-03-02T00:00:00Z", "--weeks", "2"
    )
    assert trend["totals"]["booked_seconds"] == 1_209_600
    assert trend["totals"]["capacity_seconds"] == 2_419_200
    assert trend["totals"]["utilization_percent"] == 50.0
    assert trend["totals"]["idle_asset_count"] == 0
    category = trend["categories"][0]
    assert category["category_code"] == "TOOLS"
    assert [week["utilization_percent"] for week in category["weeks"]] == [0.0, 100.0]
    assert category["change_percentage_points"] == 100.0

    # Demand forecast from that single trailing week expects both
    # assets again: peak 2.0 against a fleet of two is tight, not
    # shortage, so the report still exits 0.
    code, forecast = run_cli_json(
        db,
        capsys,
        "report",
        "forecast",
        "--as-of",
        "2026-03-04T12:00:00Z",
        "--trailing-weeks",
        "1",
        "--horizon-weeks",
        "2",
    )
    assert code == 0
    tools = next(row for row in forecast["categories"] if row["category_code"] == "TOOLS")
    assert tools["fleet_size"] == 2
    assert tools["moving_average_assets"] == 2.0
    assert tools["forecast_peak_assets"] == 2.0
    assert tools["shortfall_assets"] == 0.0
    assert tools["forecast_fleet_percent"] == 100.0
    assert tools["shortage_risk"] == "tight"

    # Revenue forecast: a confirmed two-day hire in week two commits
    # 200.00; an open quote in week three has no conversion history
    # behind it, so it contributes nothing rather than an invented
    # weight.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-03-10T09:00:00Z", "2026-03-12T09:00:00Z", "GEN-1"
    )
    ok(db, capsys, "reservation", "confirm", str(reservation["id"]))
    ok(
        db,
        capsys,
        "quote-followup",
        "record",
        "CUST-1",
        "DRILL-1",
        "--from",
        "2026-03-17T09:00:00Z",
        "--to",
        "2026-03-18T09:00:00Z",
        "--total",
        "100.00",
        "--sent-at",
        "2026-03-03T09:00:00Z",
    )
    revenue_forecast = ok(
        db,
        capsys,
        "report",
        "revenue-forecast",
        "--at",
        "2026-03-04T12:00:00Z",
        "--horizon-weeks",
        "3",
        "--history-weeks",
        "4",
    )
    assert revenue_forecast["conversion"]["basis"] == "none"
    assert revenue_forecast["conversion"]["yield_percent"] is None
    assert [week["forecast_cents"] for week in revenue_forecast["weeks"]] == [0, 20000, 0]
    assert revenue_forecast["weeks"][2]["open_quoted_cents"] == 10_000
    assert revenue_forecast["weeks"][2]["expected_open_cents"] == 0
    assert revenue_forecast["totals"]["committed_cents"] == 20_000
    assert revenue_forecast["totals"]["forecast_cents"] == 20_000
    assert revenue_forecast["totals"]["average_weekly_forecast_cents"] == 6_667
