"""Barcode/serial scan entry: resolve, checkout and return by plate."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
    run_cli,
)
from kitward import scan
from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)
END = datetime(2026, 1, 7, 9, 0, tzinfo=UTC)


def seed_machine(store: Store, *, rate: int = 3750) -> tuple[int, int]:
    depot_id, category_id = ensure_depot_category(store)
    asset_id = insert_asset(
        store,
        "GEN-1",
        depot_id,
        category_id,
        daily_rate_cents=rate,
        deposit_cents=20000,
    )
    store.connection.execute("UPDATE assets SET serial = 'SN-8842' WHERE id = ?", (asset_id,))
    customer_id = insert_customer(store, "CUST-1")
    return asset_id, customer_id


def seed_confirmed(store: Store, asset_id: int, customer_id: int, **kw: object) -> int:
    return insert_reservation(
        store,
        customer_id,
        [(asset_id, 3750)],
        starts_at=str(kw.get("starts_at", "2026-01-05T09:00:00Z")),
        ends_at=str(kw.get("ends_at", "2026-01-07T09:00:00Z")),
        quoted_cents=7500,
        deposit_cents=20000,
    )


def test_resolve_by_label_code_and_by_serial(store: Store) -> None:
    seed_machine(store)
    by_code = scan.resolve_scan(store, " gen-1\n")
    assert by_code["code"] == "GEN-1"
    assert by_code["matched_by"] == "code"
    by_serial = scan.resolve_scan(store, "sn-8842")
    assert by_serial["code"] == "GEN-1"
    assert by_serial["matched_by"] == "serial"


def test_resolve_unknown_empty_and_ambiguous(store: Store) -> None:
    asset_id, _ = seed_machine(store)
    with raises_code(NotFoundError, "scan_not_found"):
        scan.resolve_scan(store, "NOPE-9")
    with raises_code(ValidationError, "bad_scan"):
        scan.resolve_scan(store, "  \n")
    depot_id, category_id = ensure_depot_category(store)
    insert_asset(store, "SN-8842", depot_id, category_id)
    assert asset_id != 2
    with raises_code(ConflictError, "ambiguous_scan"):
        scan.resolve_scan(store, "SN-8842")


def test_scan_checkout_then_return_by_plate(store: Store) -> None:
    asset_id, customer_id = seed_machine(store)
    seed_confirmed(store, asset_id, customer_id)
    out = scan.scan_checkout(store, "clerk", "SN-8842", START, deposit_held_cents=20000)
    assert out["asset_code"] == "GEN-1"
    assert out["matched_by"] == "serial"
    assert out["rental"]["status"] == "out"
    status = scan.scan_status(store, "GEN-1")
    assert status["out_rental"]["customer_code"] == "CUST-1"
    assert status["daily_rate_cents"] == 3750
    back = scan.scan_return(store, "clerk", "gen-1", END + timedelta(hours=23), damage_cents=1000)
    assert back["rental"]["status"] == "returned"
    assert back["rental"]["late_days"] == 1
    kinds = [(c["kind"], c["amount_cents"]) for c in back["rental"]["charges_added"]]
    assert kinds == [("late", 3750), ("damage", 1000)]


def test_scan_checkout_refuses_none_or_many(store: Store) -> None:
    asset_id, customer_id = seed_machine(store)
    with raises_code(NotFoundError, "scan_no_confirmed_reservation"):
        scan.scan_checkout(store, "clerk", "GEN-1", START)
    seed_confirmed(store, asset_id, customer_id)
    seed_confirmed(
        store,
        asset_id,
        customer_id,
        starts_at="2026-01-08T09:00:00Z",
        ends_at="2026-01-09T09:00:00Z",
    )
    with raises_code(ConflictError, "ambiguous_scan"):
        scan.scan_checkout(store, "clerk", "GEN-1", START)


def test_scan_return_when_not_out(store: Store) -> None:
    seed_machine(store)
    with raises_code(StateError, "scan_not_out"):
        scan.scan_return(store, "clerk", "GEN-1", START)


def test_scan_read_failure_is_not_empty(store: Store) -> None:
    seed_machine(store)
    store.connection.execute("DROP TABLE assets")
    with raises_code(EnvironmentError_, "scan_read_failed"):
        scan.resolve_scan(store, "GEN-1")


def test_cli_scan_shows_money_with_cents(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "shop.db")
    cli_ok(db, capsys, "init")
    cli_ok(db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot")
    cli_ok(db, capsys, "category", "add", "--code", "POWER", "--name", "Power tools")
    cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        "GEN-1",
        "--name",
        "Generator",
        "--category",
        "POWER",
        "--depot",
        "MAIN",
        "--daily-rate",
        "75",
        "--deposit",
        "200",
        "--replacement",
        "900",
        "--serial",
        "SN-8842",
    )
    assert run_cli(db, "rental", "scan", "sn-8842") == 0
    out = capsys.readouterr().out
    assert "asset_code: GEN-1" in out
    assert "daily_rate_cents: 75.00" in out
    assert "deposit_cents: 200.00" in out
