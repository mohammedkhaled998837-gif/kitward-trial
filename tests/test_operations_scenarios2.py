"""More operations scenarios through the CLI, exact figures throughout.

Three depot stories: a waitlist offer that then blocks an extension, a
transfer that rebalances two depots against their capacity limits, and
the weekly planning checks — service compliance, occupancy forecast and
demand patterns — agreeing on one booked week.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    confirm_reservation_cli,
    create_reservation_cli,
    customer_balance_cli,
    hire_cli,
    return_rental_cli,
    run_cli_json,
    seed_cli,
    settle_rental_cli,
    write_json_file,
)

FLEET = (
    ("GEN-1", "Generator", "100.00", "500.00", "5000.00"),
    ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
)


def test_waitlist_offer_blocks_extension_then_both_hires_settle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET[1:])
    cli_ok(db, capsys, "customer", "add", "--code", "CUST-2", "--name", "Second Customer")

    _, rental_id = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-02-02T09:00:00Z",
        "2026-02-04T09:00:00Z",
        "DRILL-1",
        deposit="100.00",
    )
    # The next day is confirmed to CUST-2, who also queues for it in case
    # the diary changes; joining holds nothing by itself.
    held = create_reservation_cli(
        db, capsys, "CUST-2", "2026-02-04T09:00:00Z", "2026-02-05T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(held["id"]))
    queued = cli_ok(
        db,
        capsys,
        "waitlist",
        "join",
        "--customer",
        "CUST-2",
        "--asset",
        "DRILL-1",
        "--from",
        "2026-02-04T09:00:00Z",
        "--to",
        "2026-02-05T09:00:00Z",
    )
    assert queued["status"] == "waiting"

    # Cancelling the confirmed booking frees the day; the sweep offers it
    # back as a draft, which blocks nothing until CUST-2 confirms it.
    cli_ok(db, capsys, "reservation", "cancel", str(held["id"]))
    promoted = cli_ok(db, capsys, "waitlist", "promote", "--now", "2026-02-02T10:00:00Z")
    assert len(promoted) == 1
    assert promoted[0]["status"] == "promoted"
    offer_id = str(promoted[0]["reservation_id"])
    offer = cli_ok(db, capsys, "reservation", "show", offer_id)
    assert offer["status"] == "draft"
    assert offer["quoted_cents"] == 2_500
    confirm_reservation_cli(db, capsys, offer_id)

    # CUST-1 now asks to keep the drill that day. The extension is priced
    # but not available, and committing it refuses with nothing written.
    code, quote = run_cli_json(
        db, capsys, "rental", "extend-quote", str(rental_id), "--to", "2026-02-05T09:00:00Z"
    )
    assert code == 1
    assert quote["available"] is False
    assert quote["charge_cents"] == 2_500
    assert quote["extra_days"] == 1
    assert len(quote["conflicts"]) == 1
    code, refused = run_cli_json(
        db, capsys, "rental", "extend", str(rental_id), "--to", "2026-02-05T09:00:00Z"
    )
    assert code == 1
    assert refused["error"] == "booking_conflict"
    statement = cli_ok(db, capsys, "rental", "show", str(rental_id))
    assert statement["charges_cents"] == 5_000
    assert statement["due_at"] == "2026-02-04T09:00:00Z"

    # Both hires run back to back and settle to exactly zero.
    returned = return_rental_cli(db, capsys, str(rental_id), at="2026-02-04T09:00:00Z")
    assert returned["late_days"] == 0
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), "50.00", "card", "100.00")
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == 0
    # The return queued turnaround; ready before the next checkout.
    cli_ok(db, capsys, "turnaround", "ready", "DRILL-1", "--at", "2026-02-04T09:00:00Z")

    second = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        offer_id,
        "--at",
        "2026-02-04T09:00:00Z",
        "--deposit-held",
        "100.00",
    )
    return_rental_cli(db, capsys, str(second["id"]), at="2026-02-05T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-2", str(second["id"]), "25.00", "card", "100.00")
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == 0


def test_transfer_rebalances_depots_against_capacity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)
    cli_ok(db, capsys, "depot", "add", "--code", "SOUTH", "--name", "South depot")
    limits = write_json_file(
        tmp_path / "limits.json", {"MAIN": {"TOOLS": 1}, "SOUTH": {"TOOLS": 1}}
    )

    # Both assets start at MAIN: one over its limit, SOUTH empty.
    code, capacity = run_cli_json(db, capsys, "report", "capacity", "--limits-file", limits)
    assert code == 1
    assert capacity["totals"]["current"] == 2
    assert capacity["totals"]["limited_current"] == 2
    assert capacity["over_capacity_depots"] == ["MAIN"]

    # Plan the drill south. The projection moves before the asset does.
    transfer = cli_ok(
        db,
        capsys,
        "transfer",
        "plan",
        "--asset",
        "DRILL-1",
        "--to-depot",
        "SOUTH",
        "--from",
        "2026-02-03T07:00:00Z",
        "--to",
        "2026-02-03T11:00:00Z",
    )
    code, capacity = run_cli_json(db, capsys, "report", "capacity", "--limits-file", limits)
    assert code == 1  # still over at MAIN until received
    assert capacity["totals"]["projected"] == 2
    assert capacity["totals"]["transfers_out"] == 1
    assert capacity["totals"]["transfers_in"] == 1
    assert capacity["projected_over_capacity_depots"] == []

    cli_ok(db, capsys, "transfer", "dispatch", str(transfer["id"]))
    received = cli_ok(db, capsys, "transfer", "receive", str(transfer["id"]))
    assert received["status"] == "received"
    shown = cli_ok(db, capsys, "asset", "show", "DRILL-1")
    assert shown["depot_code"] == "SOUTH"

    # One asset each: both depots exactly at their limit, exit 0.
    code, capacity = run_cli_json(db, capsys, "report", "capacity", "--limits-file", limits)
    assert code == 0
    assert capacity["totals"]["current"] == 2
    assert capacity["over_capacity_depots"] == []
    assert capacity["totals"]["headroom"] == 0


def test_weekly_planning_checks_agree_on_one_booked_week(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys, assets=FLEET)

    # A 30-day plan on the generator, last done 1 January 2027: overdue
    # by 1 February, and the drill has no plan at all — a coverage gap
    # beside the compliance rate, not folded into it.
    cli_ok(
        db,
        capsys,
        "service-plan",
        "create",
        "--asset",
        "GEN-1",
        "--name",
        "Monthly service",
        "--interval-days",
        "30",
        "--last-done-at",
        "2027-01-01T09:00:00Z",
    )
    code, compliance = run_cli_json(
        db, capsys, "report", "service-compliance", "--at", "2027-02-01T09:00:00Z"
    )
    assert code == 0
    totals = compliance["totals"]
    assert totals["judged_plan_count"] == 1
    assert totals["overdue_count"] == 1
    assert totals["compliance_percent"] == 0.0
    assert totals["plan_coverage_percent"] == 50.0
    assert totals["action_required_count"] == 1
    assert [entry["asset_code"] for entry in compliance["action_required"]] == ["GEN-1"]

    # Booking the service covers the plan: compliance recovers,
    # on-schedule stays honest at zero.
    order = cli_ok(
        db,
        capsys,
        "maintenance",
        "schedule",
        "--asset",
        "GEN-1",
        "--kind",
        "Monthly service",
        "--from",
        "2027-02-01T09:00:00Z",
        "--to",
        "2027-02-02T09:00:00Z",
        "--cost",
        "40.00",
    )
    assert order["status"] == "scheduled"
    assert order["cost_cents"] == 4_000
    code, compliance = run_cli_json(
        db, capsys, "report", "service-compliance", "--at", "2027-02-01T09:00:00Z"
    )
    assert compliance["totals"]["due_covered_count"] == 1
    assert compliance["totals"]["compliance_percent"] == 100.0
    assert compliance["totals"]["on_schedule_percent"] == 0.0
    assert compliance["totals"]["action_required_count"] == 0

    # Book the drill Monday to Wednesday of the same week. Occupancy
    # counts that hire's two booked asset-days plus the generator's
    # scheduled service day; demand patterns describe the hire alone.
    booking = create_reservation_cli(
        db, capsys, "CUST-1", "2027-02-01T09:00:00Z", "2027-02-03T09:00:00Z", "DRILL-1"
    )
    assert booking["quoted_cents"] == 5_000
    confirm_reservation_cli(db, capsys, str(booking["id"]))

    forecast = cli_ok(
        db,
        capsys,
        "report",
        "occupancy-forecast",
        "--at",
        "2027-02-01T09:00:00Z",
        "--horizon-weeks",
        "1",
    )
    assert forecast["totals"]["fleet_size"] == 2
    assert forecast["totals"]["occupied_asset_days"] == 3.0
    assert forecast["totals"]["overbooked_cells"] == 0
    assert forecast["overbooked_cells"] == []

    demand = cli_ok(
        db,
        capsys,
        "report",
        "demand-patterns",
        "--from",
        "2027-02-01T00:00:00Z",
        "--to",
        "2027-03-01T00:00:00Z",
    )
    assert demand["totals"]["reservations"] == 1
    assert demand["totals"]["lines"] == 1
    assert demand["totals"]["quoted_cents"] == 5_000
    assert demand["totals"]["asset_days"] == 2.0
    assert demand["peak_hour"] == 9
    assert demand["peak_weekday"] == "Monday"
    assert demand["modal_duration_band"] == "1_to_3d"
