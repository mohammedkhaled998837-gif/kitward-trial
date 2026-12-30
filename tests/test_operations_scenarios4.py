"""More operations scenarios through the CLI, exact figures throughout.

Three depot stories: one yard read two ways (fleet availability and
depot inventory agreeing on where every asset is), a workshop quarter
where repeat repairs drag effectiveness down, and two bookings whose
quality scores land at opposite ends of the scale.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    create_service_plan_cli,
    customer_balance_cli,
    hire_cli,
    return_rental_cli,
    schedule_maintenance_cli,
    seed_cli,
    settle_rental_cli,
)

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
    ("SAW-1", "Cut-off saw", "10.00", "50.00", "200.00"),
)


def test_one_yard_read_two_ways(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "depot", "add", "--code", "SOUTH", "--name", "South depot")

    # The saw moves south before the week starts.
    transfer = cli_ok(
        db,
        capsys,
        "transfer",
        "plan",
        "--asset",
        "SAW-1",
        "--to-depot",
        "SOUTH",
        "--from",
        "2027-02-01T07:00:00Z",
        "--to",
        "2027-02-01T11:00:00Z",
    )
    cli_ok(db, capsys, "transfer", "dispatch", str(transfer["id"]))
    cli_ok(db, capsys, "transfer", "receive", str(transfer["id"]))

    # The generator goes out Monday to Wednesday and does not come
    # back; the drill is promised from Thursday morning.
    hire_cli(
        db,
        capsys,
        "CUST-1",
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    booking = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-04T09:00:00Z", "2027-02-05T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(booking["id"]))

    # Thursday 10:00, over the default fourteen-day horizon: the saw
    # is free throughout, the drill frees Friday 09:00 (thirteen days
    # and an hour of the horizon), and the unreturned generator
    # blocks the whole horizon however overdue it gets.
    availability = cli_ok(
        db, capsys, "report", "fleet-availability", "--at", "2027-02-04T10:00:00Z"
    )
    states = {asset["asset_code"]: asset for asset in availability["assets"]}
    assert states["SAW-1"]["state"] == "available"
    assert states["SAW-1"]["available_days"] == 14.0
    assert states["DRILL-1"]["state"] == "reserved"
    assert states["DRILL-1"]["available_from"] == "2027-02-05T09:00:00Z"
    assert states["DRILL-1"]["available_days"] == 13.04
    assert states["GEN-1"]["state"] == "out_on_hire"
    assert states["GEN-1"]["overdue"] is True
    assert states["GEN-1"]["available_days"] == 0.0
    totals = availability["totals"]
    assert totals["asset_count"] == 3
    assert totals["available_now_count"] == 1
    assert totals["available_now_percent"] == 33.33
    assert totals["overdue_count"] == 1
    assert totals["available_asset_days"] == 27.04
    assert totals["capacity_asset_days"] == 42.0
    assert totals["availability_percent"] == 64.38

    # The inventory read of the same instant: MAIN homes the
    # generator and the drill but only the drill is on the shelf;
    # SOUTH homes and holds the saw. The piles partition the fleet.
    inventory = cli_ok(db, capsys, "report", "depot-inventory", "--at", "2027-02-04T10:00:00Z")
    depots = {row["code"]: row for row in inventory["depots"]}
    main = depots["MAIN"]
    assert main["homed"] == {"count": 2, "replacement_cents": 545_000, "daily_rate_cents": 12_500}
    assert main["on_hand"]["count"] == 1
    assert main["on_hand"]["replacement_cents"] == 45_000
    assert main["out_on_hire"]["count"] == 1
    assert main["out_on_hire"]["replacement_cents"] == 500_000
    assert main["overdue_out_count"] == 1
    assert main["on_hand_share_percent"] == 50.0
    south = depots["SOUTH"]
    assert south["homed"]["count"] == 1
    assert south["on_hand"]["count"] == 1
    assert south["on_hand"]["replacement_cents"] == 20_000
    assert south["on_hand_share_percent"] == 100.0
    totals = inventory["totals"]
    assert totals["homed"] == {"count": 3, "replacement_cents": 565_000, "daily_rate_cents": 13_500}
    assert totals["on_hand"]["count"] == 2
    assert totals["on_hand"]["replacement_cents"] == 65_000
    assert totals["out_on_hire"]["count"] == 1
    assert totals["on_hand_share_percent"] == 66.67
    assert totals["overdue_out_count"] == 1


def _complete_order(
    db: str,
    capsys: pytest.CaptureFixture[str],
    asset_code: str,
    *,
    kind: str,
    starts_at: str,
    ends_at: str,
    cost: str,
) -> None:
    status, order = schedule_maintenance_cli(
        db, capsys, asset_code, kind=kind, starts_at=starts_at, ends_at=ends_at, cost=cost
    )
    assert status == 0, order
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    done = cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", cost)
    assert done["status"] == "done"


def test_repeat_repairs_drag_effectiveness_down(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET[:2])
    for code in ("GEN-1", "DRILL-1"):
        create_service_plan_cli(
            db,
            capsys,
            code,
            name="service",
            interval_days="30",
            last_done_at="2027-01-01T09:00:00Z",
        )

    # The drill gets its planned service and nothing else. The
    # generator gets the same service, then two repairs inside the
    # thirty-day repeat window.
    _complete_order(
        db,
        capsys,
        "DRILL-1",
        kind="service",
        starts_at="2027-02-02T09:00:00Z",
        ends_at="2027-02-03T09:00:00Z",
        cost="25.00",
    )
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2027-02-02T09:00:00Z",
        ends_at="2027-02-03T09:00:00Z",
        cost="40.00",
    )
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="repair",
        starts_at="2027-02-10T09:00:00Z",
        ends_at="2027-02-11T09:00:00Z",
        cost="60.00",
    )
    _complete_order(
        db,
        capsys,
        "GEN-1",
        kind="repair",
        starts_at="2027-02-20T09:00:00Z",
        ends_at="2027-02-21T09:00:00Z",
        cost="60.00",
    )

    # The ninety-day quarter judges every order: the generator's
    # service and first repair both saw a corrective order start
    # within thirty days of ending, so only the last repair counts
    # as fixed first time. Gaps of seven and nine days average eight.
    report = cli_ok(
        db,
        capsys,
        "report",
        "maintenance-effectiveness",
        "--from",
        "2027-01-01T00:00:00Z",
        "--to",
        "2027-04-01T00:00:00Z",
    )
    assets = {asset["asset_code"]: asset for asset in report["assets"]}
    gen = assets["GEN-1"]
    assert (gen["orders"], gen["preventive_orders"], gen["corrective_orders"]) == (3, 1, 2)
    assert gen["planned_share_percent"] == 33.33
    assert gen["cost_cents"] == 16_000
    assert gen["downtime_days"] == 3.0
    assert (gen["judged_orders"], gen["first_time_fix_orders"]) == (3, 1)
    assert gen["first_time_fix_percent"] == 33.33
    assert gen["repeat_orders"] == 2
    assert gen["repeat_rate_percent"] == 100.0
    assert gen["mean_days_to_repeat"] == 8.0
    assert gen["availability_percent"] == 96.67
    # 10 planned + 10 first-time-fix + 0 no-repeat + 19.33 availability.
    assert gen["effectiveness_score"] == 39.33
    assert gen["band"] == "ineffective"

    drill = assets["DRILL-1"]
    assert (drill["orders"], drill["preventive_orders"], drill["corrective_orders"]) == (1, 1, 0)
    assert drill["planned_share_percent"] == 100.0
    assert drill["first_time_fix_percent"] == 100.0
    assert drill["repeat_orders"] == 0
    assert drill["availability_percent"] == 98.89
    assert drill["effectiveness_score"] == 99.78
    assert drill["band"] == "excellent"

    totals = report["totals"]
    assert (totals["orders"], totals["preventive_orders"], totals["corrective_orders"]) == (4, 2, 2)
    assert totals["planned_share_percent"] == 50.0
    assert totals["cost_cents"] == 18_500
    assert totals["first_time_fix_percent"] == 50.0
    assert totals["repeat_rate_percent"] == 100.0
    assert totals["availability_percent"] == 97.78
    # 15 planned + 15 first-time-fix + 0 no-repeat + 19.56 availability.
    assert totals["effectiveness_score"] == 49.56


def test_perfect_and_cancelled_bookings_score_apart(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET[:2])

    # One textbook hire: out on time, back on time, paid in full,
    # deposit refunded whole.
    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2027-02-01T09:00:00Z",
        "2027-02-03T09:00:00Z",
        "GEN-1",
        deposit="500.00",
    )
    return_rental_cli(db, capsys, str(rental_id), at="2027-02-03T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), "200.00", "card", "500.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0

    # And one booking that never happens.
    booking = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-08T09:00:00Z", "2027-02-09T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(booking["id"]))
    cli_ok(db, capsys, "reservation", "cancel", str(booking["id"]))

    # Booking quality cohorts by creation, so the window opens
    # before either reservation was made. The perfect hire scores
    # 100 and the cancellation 0; the mean and median sit at 50.
    report = cli_ok(
        db,
        capsys,
        "report",
        "booking-quality",
        "--from",
        "2026-01-01T00:00:00Z",
        "--to",
        "2028-01-01T00:00:00Z",
    )
    totals = report["totals"]
    assert totals["booking_count"] == 2
    assert totals["mean_score"] == 50.0
    assert totals["median_score"] == 50.0
    assert totals["perfect_count"] == 1
    assert totals["quoted_cents"] == 22_500
    assert totals["billed_cents"] == 20_000
    assert totals["cash_cents"] == 20_000
    assert totals["outstanding_cents"] == 0
    assert totals["at_risk_count"] == 1
    assert totals["at_risk_quoted_cents"] == 2_500
    assert totals["band_counts"]["excellent"] == 1
    assert totals["band_counts"]["critical"] == 1

    bookings = {entry["status"]: entry for entry in report["bookings"]}
    assert bookings["fulfilled"]["score"] == 100.0
    assert bookings["fulfilled"]["band"] == "excellent"
    assert bookings["fulfilled"]["reasons"] == []
    assert bookings["cancelled"]["score"] == 0.0
    assert bookings["cancelled"]["band"] == "critical"
    assert bookings["cancelled"]["reasons"] == ["cancelled"]
