"""Eighth billing scenario suite, end to end through the CLI.

Three stories over one shared ledger: the cancellation trends
reading the order book by creation month, the late trends reading
returned rentals by return month, and the damage trends reading
the same returns with gross, credits and net kept apart. Bookings
are created today, so the cancellation window follows the
calendar; returns fall in December 2026, so that window is fixed.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    add_customer_cli,
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    hire_cli,
    pay_rental_cli,
    refund_deposit_cli,
    report_cli,
    return_rental_cli,
    seed_cli,
)

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)
RETURN_WINDOW = ("--from", "2026-12-01T00:00:00Z", "--to", "2027-03-01T00:00:00Z")


def _shared_ledger(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Two hires, one cancelled booking and one draft.

    CUST-1 hires the whole kit (generator 100.00 and drill 40.00 a
    day) for two days and brings it back 27 hours after the due
    instant: past the two-hour grace by 25 hours, so two late
    days at the summed 140.00 rate. Rental 280.00, late 280.00,
    damage 20.00 and cleaning 10.00, less a 10.00 goodwill credit
    and a 5.00 damage credit, net to 575.00. They pay 500.00 and
    get 625.00 of the 700.00 deposit back, so 75.00 is owed
    against 75.00 of custody still held. CUST-2 hires the drill
    alone for a day at 40.00, returns it an hour after the due
    instant, inside grace, pays in full and gets the 200.00
    deposit back whole. Behind those hires sit a confirmed
    generator booking CUST-1 then cancelled, quoted 100.00, and
    a drill draft CUST-2 never confirmed, quoted 40.00. All four
    bookings were created today, whatever month the hires fall
    in.
    """
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")
    cli_ok(
        db,
        capsys,
        "kit",
        "create",
        "--code",
        "KIT-1",
        "--name",
        "Site kit",
        "--asset",
        "GEN-1",
        "--asset",
        "DRILL-1",
    )

    _, rental_one = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="700.00",
    )
    returned = return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-12-05T12:00:00Z",
        damage="20.00",
        cleaning="10.00",
    )
    assert returned["late_days"] == 2
    # Returns queue turnaround; ready before either asset is hired again.
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-12-05T12:00:00Z")
    cli_ok(db, capsys, "turnaround", "ready", "GEN-1", "--at", "2026-12-05T12:00:00Z")
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_one),
        "--kind",
        "other",
        "--amount",
        "-10.00",
        "--note",
        "Goodwill: late delivery by us",
    )
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_one),
        "--kind",
        "damage",
        "--amount",
        "-5.00",
        "--note",
        "Part of the damage was fair wear",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_one), "500.00", "card")
    refund_deposit_cli(db, capsys, str(rental_one), "625.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 7_500

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-12-07T09:00:00Z",
        "2026-12-08T09:00:00Z",
        "DRILL-1",
        deposit="200.00",
    )
    returned = return_rental_cli(db, capsys, str(rental_two), at="2026-12-08T10:00:00Z")
    assert returned["late_days"] == 0
    pay_rental_cli(db, capsys, "CUST-2", str(rental_two), "40.00", "card")
    refund_deposit_cli(db, capsys, str(rental_two), "200.00")
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == 0

    dropped = create_reservation_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-10T09:00:00Z",
        "2026-12-11T09:00:00Z",
        "GEN-1",
    )
    confirm_reservation_cli(db, capsys, str(dropped["id"]))
    cancelled = cli_ok(db, capsys, "reservation", "cancel", str(dropped["id"]))
    assert cancelled["status"] == "cancelled"
    draft = create_reservation_cli(
        db,
        capsys,
        "CUST-2",
        "2026-12-12T09:00:00Z",
        "2026-12-13T09:00:00Z",
        "DRILL-1",
    )
    assert draft["status"] == "draft"


def _creation_window() -> tuple[str, str, str, str]:
    """This month and the two before it, as --from/--to argv."""
    now = datetime.now(timezone.utc)
    month_index = now.year * 12 + (now.month - 1)

    def month_start(index: int) -> str:
        return f"{index // 12:04d}-{index % 12 + 1:02d}-01T00:00:00Z"

    return ("--from", month_start(month_index - 2), "--to", month_start(month_index + 1))


def test_cancellation_trends_read_the_order_book(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)
    window = _creation_window()

    # All four bookings were created this month. CUST-1 booked
    # the kit hire and the generator day and cancelled the
    # second: two bookings, one cancelled, quoted 380.00 of
    # which 100.00 was cancelled, releasing one asset-day.
    # CUST-2's fulfilled hire and unconfirmed draft both stay
    # in the denominator, so the fleet rate is one in four.
    # One booked month cannot carry a direction.
    customer = report_cli(db, capsys, "customer-cancellation-trend", *window)
    totals = customer["totals"]
    assert totals["bookings"] == 4
    assert totals["cancelled"] == 1
    assert totals["cancellation_rate_percent"] == 25.0
    assert totals["quoted_cents"] == 46_000
    assert totals["cancelled_quoted_cents"] == 10_000
    assert totals["released_asset_seconds"] == 86_400
    rows = {row["customer_code"]: row for row in customer["customers"]}
    assert rows["CUST-1"]["bookings"] == 2
    assert rows["CUST-1"]["cancelled"] == 1
    assert rows["CUST-1"]["kept"] == 1
    assert rows["CUST-1"]["cancellation_rate_percent"] == 50.0
    assert rows["CUST-1"]["quoted_cents"] == 38_000
    assert rows["CUST-1"]["cancelled_quoted_cents"] == 10_000
    assert rows["CUST-1"]["direction"] == "insufficient_data"
    assert rows["CUST-2"]["bookings"] == 2
    assert rows["CUST-2"]["cancelled"] == 0
    assert rows["CUST-2"]["quoted_cents"] == 8_000
    assert [month["bookings"] for month in customer["months"]] == [0, 0, 4]

    # The asset view counts the kit booking once per line, so
    # five line-bookings carry the same one cancellation. The
    # kit quote splits evenly, 140.00 to each asset, so the
    # generator carries 240.00 of quote with 100.00 lost and
    # the drill 220.00 with nothing lost; the draft is one of
    # the drill's three bookings.
    asset = report_cli(db, capsys, "asset-cancellation-trend", *window)
    totals = asset["totals"]
    assert totals["bookings"] == 5
    assert totals["lost"] == 1
    assert totals["cancellation_rate_percent"] == 20.0
    rows = {row["asset_code"]: row for row in asset["assets"]}
    assert rows["GEN-1"]["bookings"] == 2
    assert rows["GEN-1"]["lost"] == 1
    assert rows["GEN-1"]["quoted_lost_cents"] == 10_000
    assert rows["GEN-1"]["released_days"] == 1.0
    assert rows["DRILL-1"]["bookings"] == 3
    assert rows["DRILL-1"]["lost"] == 0
    assert rows["DRILL-1"]["quoted_lost_cents"] == 0


def test_late_trends_read_the_returned_cohort(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # Two rentals came back in December: the kit two billable
    # days late, the drill inside grace. Expected and charged
    # agree at 280.00, two days at the summed 140.00 rate, and
    # the grace return is counted beside the late one, never
    # inside the rate. The cancelled booking and the draft
    # never became rentals and appear nowhere here.
    customer = report_cli(db, capsys, "customer-late-trend", *RETURN_WINDOW)
    totals = customer["totals"]
    assert totals["returns"] == 2
    assert totals["late"] == 1
    assert totals["on_time"] == 1
    assert totals["late_rate_percent"] == 50.0
    assert totals["within_grace_count"] == 1
    assert totals["total_late_days"] == 2
    assert totals["late_charged_cents"] == 28_000
    assert totals["late_expected_cents"] == 28_000
    assert totals["late_variance_cents"] == 0
    rows = {row["customer_code"]: row for row in customer["customers"]}
    assert rows["CUST-1"]["returns"] == 1
    assert rows["CUST-1"]["late"] == 1
    assert rows["CUST-1"]["late_rate_percent"] == 100.0
    assert rows["CUST-1"]["direction"] == "insufficient_data"
    assert rows["CUST-2"]["returns"] == 1
    assert rows["CUST-2"]["late"] == 0
    assert rows["CUST-2"]["within_grace_count"] == 1

    # Per asset the kit return counts once per line: three
    # line-returns, two of them late, four asset-days of late
    # time. Expected follows each line's own rate, 200.00 for
    # the generator and 80.00 for the drill, while the charged
    # 280.00 splits evenly across the lines, so the variance
    # is -60.00 on one asset and +60.00 on the other and the
    # fleet variance is exactly zero.
    asset = report_cli(db, capsys, "asset-late-trend", *RETURN_WINDOW)
    totals = asset["totals"]
    assert totals["returns"] == 3
    assert totals["late"] == 2
    assert totals["late_rate_percent"] == 66.67
    assert totals["late_days"] == 4
    assert totals["expected_cents"] == 28_000
    assert totals["charged_cents"] == 28_000
    assert totals["variance_cents"] == 0
    assert totals["still_out_overdue"] == 0
    rows = {row["asset_code"]: row for row in asset["assets"]}
    assert rows["GEN-1"]["returns"] == 1
    assert rows["GEN-1"]["late"] == 1
    assert rows["GEN-1"]["expected_cents"] == 20_000
    assert rows["GEN-1"]["charged_cents"] == 14_000
    assert rows["GEN-1"]["variance_cents"] == -6_000
    assert rows["DRILL-1"]["returns"] == 2
    assert rows["DRILL-1"]["late"] == 1
    assert rows["DRILL-1"]["expected_cents"] == 8_000
    assert rows["DRILL-1"]["charged_cents"] == 14_000
    assert rows["DRILL-1"]["variance_cents"] == 6_000


def test_damage_trends_keep_gross_credits_and_net_apart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _shared_ledger(db, capsys)

    # The kit return carries 20.00 of damage less the 5.00
    # fair-wear credit: gross, credits and net stay apart, and
    # the credit does not un-damage the return. The drill's
    # solo return is clean, so one of two returns is damaged.
    # The 10.00 goodwill credit is kind other and the 10.00
    # cleaning charge is not damage; neither appears here.
    customer = report_cli(db, capsys, "customer-damage-trend", *RETURN_WINDOW)
    totals = customer["totals"]
    assert totals["returns"] == 2
    assert totals["damaged"] == 1
    assert totals["undamaged"] == 1
    assert totals["damage_rate_percent"] == 50.0
    assert totals["damage_gross_cents"] == 2_000
    assert totals["damage_credits_cents"] == 500
    assert totals["damage_net_cents"] == 1_500
    rows = {row["customer_code"]: row for row in customer["customers"]}
    assert rows["CUST-1"]["returns"] == 1
    assert rows["CUST-1"]["damaged"] == 1
    assert rows["CUST-1"]["damage_rate_percent"] == 100.0
    assert rows["CUST-1"]["direction"] == "insufficient_data"
    assert rows["CUST-2"]["returns"] == 1
    assert rows["CUST-2"]["damaged"] == 0

    # Per asset the damaged kit return counts on both lines:
    # three line-returns, two damaged. Gross and the credit
    # split evenly across the lines, 10.00 and -2.50 each, so
    # each asset nets 7.50 and the fleet net is the same 15.00
    # the customer view reports. Nothing is still out, so open
    # damage is zero beside the trend.
    asset = report_cli(db, capsys, "asset-damage-trend", *RETURN_WINDOW)
    totals = asset["totals"]
    assert totals["returns"] == 3
    assert totals["damaged"] == 2
    assert totals["clean"] == 1
    assert totals["damage_rate_percent"] == 66.67
    assert totals["gross_cents"] == 2_000
    assert totals["credits_cents"] == -500
    assert totals["net_cents"] == 1_500
    assert totals["open_damaged"] == 0
    assert totals["open_net_cents"] == 0
    rows = {row["asset_code"]: row for row in asset["assets"]}
    for code in ("GEN-1", "DRILL-1"):
        assert rows[code]["damaged"] == 1
        assert rows[code]["gross_cents"] == 1_000
        assert rows[code]["credits_cents"] == -250
        assert rows[code]["net_cents"] == 750
    assert rows["GEN-1"]["returns"] == 1
    assert rows["DRILL-1"]["returns"] == 2
