"""Operations edge cases through the CLI: touching windows and reversals.

Every figure is exact cents. The window tests pin half-open boundaries
to the second across bookings and maintenance; the delivery test proves
a failed trip's fee reverses exactly once and a completion cannot
predate its schedule; the stocktake test pins expected-versus-seen
counting while an asset is out on hire.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import (
    checkout_cli,
    cli_ok,
    complete_delivery_cli,
    confirm_reservation_cli,
    create_reservation_cli,
    run_cli_json,
    schedule_delivery_cli,
    schedule_maintenance_cli,
    seed_cli,
    show_rental_cli,
    stocktake_cli,
)


def test_touching_windows_confirm_and_one_second_overlap_refuses(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)

    # Back-to-back hires share the 09:00 boundary without clashing.
    first = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    assert first["quoted_cents"] == 2_500
    confirm_reservation_cli(db, capsys, str(first["id"]))
    second = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-03T09:00:00Z", "2026-02-04T09:00:00Z", "DRILL-1"
    )
    confirmed = confirm_reservation_cli(db, capsys, str(second["id"]))
    assert confirmed["status"] == "confirmed"
    assert confirmed["quoted_cents"] == 2_500

    # Starting one second before the first hire ends is a real overlap.
    clashing = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-03T08:59:59Z", "2026-02-04T09:00:00Z", "DRILL-1"
    )
    code, document = run_cli_json(db, capsys, "reservation", "confirm", str(clashing["id"]))
    assert code == 1
    assert document["error"] == "booking_conflict"
    shown = cli_ok(db, capsys, "reservation", "show", str(clashing["id"]))
    assert shown["status"] == "draft"

    # Maintenance may start exactly when the second hire ends...
    code, order = schedule_maintenance_cli(
        db,
        capsys,
        "DRILL-1",
        kind="service",
        starts_at="2026-02-04T09:00:00Z",
        ends_at="2026-02-04T12:00:00Z",
        cost="40.00",
    )
    assert code == 0
    assert order["status"] == "scheduled"
    assert order["cost_cents"] == 4_000

    # ...but a second order overlapping it by one second is refused.
    code, document = schedule_maintenance_cli(
        db,
        capsys,
        "DRILL-1",
        kind="repair",
        starts_at="2026-02-04T11:59:59Z",
        ends_at="2026-02-04T13:00:00Z",
    )
    assert code == 1
    assert document["error"] == "maintenance_conflict"
    orders = cli_ok(db, capsys, "maintenance", "list", "--asset", "DRILL-1")
    assert [entry["id"] for entry in orders] == [order["id"]]


def test_failed_delivery_fee_reverses_and_completion_cannot_predate_schedule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    rental = checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="100.00"
    )
    rental_id = str(rental["id"])
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 5_000

    # Scheduling charges the 20.00 fee straight away.
    job = schedule_delivery_cli(
        db,
        capsys,
        rental_id,
        kind="delivery",
        address="Site cabin, Harbor Road",
        at="2026-02-02T11:00:00Z",
        fee="20.00",
    )
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 7_000

    # Failing the trip reverses the fee exactly; the hire charge stands.
    failed = cli_ok(db, capsys, "delivery", "fail", str(job["id"]), "--reason", "Gate locked")
    assert failed["status"] == "failed"
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 5_000

    # A fresh job can be scheduled, but cannot complete before its time.
    job = schedule_delivery_cli(
        db,
        capsys,
        rental_id,
        kind="delivery",
        address="Site cabin, Harbor Road",
        at="2026-02-02T14:00:00Z",
        fee="20.00",
    )
    cli_ok(db, capsys, "delivery", "dispatch", str(job["id"]))
    code, document = complete_delivery_cli(db, capsys, str(job["id"]), at="2026-02-02T13:59:59Z")
    assert code == 2
    assert document["error"] == "bad_time"
    code, done = complete_delivery_cli(db, capsys, str(job["id"]), at="2026-02-02T14:00:00Z")
    assert code == 0
    assert done["status"] == "done"

    # The day's manifest counts both jobs; only the done fee is net.
    manifest = cli_ok(db, capsys, "delivery", "manifest", "2026-02-02")
    assert manifest["total_fee_cents"] == 4_000
    assert manifest["net_fee_cents"] == 2_000
    statement = show_rental_cli(db, capsys, rental_id)
    assert statement["charges_cents"] == 7_000


def test_stocktake_counts_expected_while_asset_is_out(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(
        db,
        capsys,
        assets=(
            ("DRILL-1", "Rotary drill", "25.00", "100.00", "450.00"),
            ("SAW-1", "Cut-off saw", "25.00", "100.00", "450.00"),
        ),
    )

    # Both assets on the shelf: a full count is clean and exits 0.
    code, count = stocktake_cli(db, capsys, "show", "MAIN", "DRILL-1", "SAW-1")
    assert code == 0
    assert count["clean"] is True
    assert count["expected_count"] == 2
    assert count["matched_count"] == 2

    # Check the drill out. It stays registered at MAIN and available in
    # the register, so the count still expects it: seeing only the saw
    # reports the drill missing rather than quietly excusing it.
    reservation = create_reservation_cli(
        db, capsys, "CUST-1", "2026-02-02T09:00:00Z", "2026-02-03T09:00:00Z", "DRILL-1"
    )
    confirm_reservation_cli(db, capsys, str(reservation["id"]))
    checkout_cli(
        db, capsys, str(reservation["id"]), at="2026-02-02T09:00:00Z", deposit_held="100.00"
    )
    code, count = stocktake_cli(db, capsys, "show", "MAIN", "SAW-1")
    assert code == 1
    assert count["clean"] is False
    assert count["expected_count"] == 2
    assert count["matched_count"] == 1
    assert [entry["code"] for entry in count["missing"]] == ["DRILL-1"]
    assert count["unexpected"] == []

    # Recording the same count writes the evidence and keeps the verdict.
    code, recorded = stocktake_cli(db, capsys, "record", "MAIN", "SAW-1")
    assert code == 1
    assert recorded["missing_count"] == 1
    assert recorded["unexpected_count"] == 0
