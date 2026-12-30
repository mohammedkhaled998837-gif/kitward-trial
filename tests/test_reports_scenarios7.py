"""Booking, cancellation and late trends end to end, exact figures.

Three stories over the order-book trend reports added after the
sixth scenario suite: the booking trends reading one December
order book for February hires; the cancellation trends over the
same cohort, where one confirmed booking is dropped; and the
late trends over the February returns, where the kit comes back
two billable days late and the split of its late charge is exact.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    hire_cli,
    report_cli,
    return_rental_cli,
    seed_cli,
    window_cli_args,
)

FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)
# Bookings are taken in December 2026 for February 2027 hires, so
# the creation cohort and the hire months never overlap.
ORDER_BOOK = window_cli_args("2026-12-01T00:00:00Z", "2027-03-01T00:00:00Z")
FEBRUARY = window_cli_args("2027-02-01T00:00:00Z", "2027-03-01T00:00:00Z")
DAY = 86_400


def _order_book(db: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Four December bookings for February, one dropped, one late.

    CUST-1 hires the whole kit (generator at 100.00 a day, drill
    at 40.00) for two days, quoted 280.00, and returns it two
    days and two hours after it was due: two billable late days
    at the combined 140.00 rate, a 280.00 late charge. CUST-2
    hires the generator alone for two days, quoted 200.00, back
    on time. CUST-1 also confirms the drill alone for two days,
    quoted 80.00, then cancels it; CUST-2 leaves a matching
    drill booking as a draft, quoted 80.00.
    """
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "customer", "add", "--code", "CUST-2", "--name", "Beta Sites")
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
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="600.00",
    )
    return_rental_cli(db, capsys, str(rental_one), at="2027-02-05T11:00:00Z")
    # Returned assets sit in turnaround until marked ready.
    cli_ok(db, capsys, "turnaround", "ready", "GEN-1", "--at", "2027-02-05T11:00:00Z")
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2027-02-05T11:00:00Z")

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2027-02-09T09:00:00Z",
        "2027-02-11T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2027-02-11T09:00:00Z")

    dropped = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-16T09:00:00Z", "2027-02-18T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(dropped["id"]))
    cli_ok(db, capsys, "reservation", "cancel", str(dropped["id"]))

    create_reservation_cli(
        db, capsys, "CUST-2", "2027-02-16T09:00:00Z", "2027-02-18T09:00:00Z", "DRILL-1"
    )


def test_booking_trends_read_the_december_order_book(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _order_book(db, capsys)

    # Bookings count in their creation month, whatever the hire
    # month or outcome: all four land in December, none in the
    # February they were for. Quoted cents split evenly across a
    # booking's lines in the asset view, so the kit hire's
    # 280.00 reads 140.00 on each asset, and only firm bookings
    # carry quoted money there.
    asset = report_cli(db, capsys, "asset-booking-trend", *ORDER_BOOK)
    totals = asset["totals"]
    assert totals["bookings"] == 5  # four bookings, five lines
    assert totals["firm_bookings"] == 3
    assert totals["quoted_cents"] == 48_000
    assert [month["bookings"] for month in asset["months"]] == [5, 0, 0]
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["GEN-1"]["bookings"] == 2
    assert by_code["GEN-1"]["firm_bookings"] == 2
    assert by_code["GEN-1"]["quoted_cents"] == 34_000  # 140.00 + 200.00
    assert by_code["DRILL-1"]["bookings"] == 3
    assert by_code["DRILL-1"]["firm_bookings"] == 1
    assert by_code["DRILL-1"]["quoted_cents"] == 14_000

    # The customer view counts each booking once at its whole
    # quoted value, drafts and cancellations included in the
    # cohort: 280.00 + 200.00 + 80.00 + 80.00 is 640.00.
    customer = report_cli(db, capsys, "customer-booking-trend", *ORDER_BOOK)
    totals = customer["totals"]
    assert totals["bookings"] == 4
    assert totals["converted"] == 2
    assert totals["cancelled"] == 1
    assert totals["draft"] == 1
    assert totals["conversion_percent"] == 50.0
    assert totals["quoted_cents"] == 64_000
    by_code = {row["customer_code"]: row for row in customer["customers"]}
    assert by_code["CUST-1"]["bookings"] == 2
    assert by_code["CUST-1"]["quoted_cents"] == 36_000
    assert by_code["CUST-2"]["bookings"] == 2
    assert by_code["CUST-2"]["quoted_cents"] == 28_000

    depot = report_cli(db, capsys, "depot-booking-trend", *ORDER_BOOK)
    assert depot["totals"]["bookings"] == 4
    assert depot["depots"][0]["depot_code"] == "MAIN"
    assert depot["depots"][0]["bookings"] == 4

    category = report_cli(db, capsys, "category-booking-trend", *ORDER_BOOK)
    assert category["totals"]["bookings"] == 4
    assert category["categories"][0]["category_code"] == "TOOLS"
    assert category["categories"][0]["bookings"] == 4


def test_cancellation_trends_over_the_same_cohort(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _order_book(db, capsys)

    # One of the four December bookings was cancelled, with
    # months of notice: a 25.0% cohort rate, 80.00 of quoted
    # value lost and two drill-days released. The draft stays in
    # the denominator and is not a cancellation.
    customer = report_cli(db, capsys, "customer-cancellation-trend", *ORDER_BOOK)
    totals = customer["totals"]
    assert totals["bookings"] == 4
    assert totals["cancelled"] == 1
    assert totals["cancellation_rate_percent"] == 25.0
    assert totals["cancelled_quoted_cents"] == 8_000
    assert totals["released_asset_seconds"] == 2 * DAY
    assert totals["short_notice_count"] == 0
    assert totals["unknown_notice_count"] == 0
    by_code = {row["customer_code"]: row for row in customer["customers"]}
    assert by_code["CUST-1"]["bookings"] == 2
    assert by_code["CUST-1"]["cancelled"] == 1
    assert by_code["CUST-1"]["cancellation_rate_percent"] == 50.0
    assert by_code["CUST-2"]["cancelled"] == 0
    assert by_code["CUST-2"]["cancellation_rate_percent"] == 0.0

    # Per asset line the cohort is five bookings with the same
    # one loss, so the fleet rate reads 20.0% and the drill
    # carries the whole loss.
    asset = report_cli(db, capsys, "asset-cancellation-trend", *ORDER_BOOK)
    totals = asset["totals"]
    assert totals["bookings"] == 5
    assert totals["lost"] == 1
    assert totals["cancellation_rate_percent"] == 20.0
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["DRILL-1"]["lost"] == 1
    assert by_code["GEN-1"]["lost"] == 0


def test_late_trends_over_the_february_returns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    _order_book(db, capsys)

    # The kit came back two billable days late: expected late
    # money is two days at each line's own rate (200.00 on the
    # generator, 80.00 on the drill), while the 280.00 late
    # charge splits evenly across the lines, 140.00 each. The
    # variances are equal and opposite and the fleet variance is
    # exactly zero; the generator's second hire came back on
    # time, so its rate is one late return of two.
    asset = report_cli(db, capsys, "asset-late-trend", *FEBRUARY)
    totals = asset["totals"]
    assert totals["returns"] == 3
    assert totals["late"] == 2
    assert totals["late_rate_percent"] == 66.67
    assert totals["late_days"] == 4
    assert totals["expected_cents"] == 28_000
    assert totals["charged_cents"] == 28_000
    assert totals["variance_cents"] == 0
    by_code = {row["asset_code"]: row for row in asset["assets"]}
    assert by_code["GEN-1"]["returns"] == 2
    assert by_code["GEN-1"]["late"] == 1
    assert by_code["GEN-1"]["late_rate_percent"] == 50.0
    assert by_code["GEN-1"]["expected_cents"] == 20_000
    assert by_code["GEN-1"]["charged_cents"] == 14_000
    assert by_code["GEN-1"]["variance_cents"] == -6_000
    assert by_code["DRILL-1"]["returns"] == 1
    assert by_code["DRILL-1"]["late"] == 1
    assert by_code["DRILL-1"]["expected_cents"] == 8_000
    assert by_code["DRILL-1"]["charged_cents"] == 14_000
    assert by_code["DRILL-1"]["variance_cents"] == 6_000

    # Per customer the same February is two returns, one late.
    customer = report_cli(db, capsys, "customer-late-trend", *FEBRUARY)
    totals = customer["totals"]
    assert totals["returns"] == 2
    assert totals["late"] == 1
    assert totals["late_rate_percent"] == 50.0
    by_code = {row["customer_code"]: row for row in customer["customers"]}
    assert by_code["CUST-1"]["late"] == 1
    assert by_code["CUST-1"]["late_rate_percent"] == 100.0
    assert by_code["CUST-2"]["late"] == 0
    assert by_code["CUST-2"]["late_rate_percent"] == 0.0
