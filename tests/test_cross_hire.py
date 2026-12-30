"""Cross-hire: supplier asset hired in for a booking, never fleet."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import at, cli_ok, insert_reservation, insert_vendor, seed_cli, seed_fleet
from kitward.cross_hire import (
    cancel_cross_hire,
    create_cross_hire,
    get_cross_hire,
    list_cross_hires,
    receive_cross_hire,
    return_cross_hire,
)
from kitward.errors import ConflictError, EnvironmentError_, StateError, ValidationError
from kitward.store import Store
from kitward.vendors import deactivate_vendor


@pytest.fixture()
def seeded(store: Store) -> Store:
    seed_fleet(store)
    insert_vendor(store, "ACME", "Acme Hire")
    insert_reservation(
        store,
        1,
        [(1, 10_000)],
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-04T09:00:00Z",
        quoted_cents=20_000,
    )
    return store


def _create(store: Store, actor: str, **overrides: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "vendor_code": "ACME",
        "reservation_id": 1,
        "description": "Supplier generator 20kVA",
        "starts_at": at(hours=-1),
        "supplier_return_due_at": at(days=2, hours=-2),
        "supplier_cost_cents": 7_500,
        "customer_charge_cents": 10_000,
        "supplier_ref": "SUP-9",
    }
    kwargs.update(overrides)
    return create_cross_hire(store, actor, **kwargs)  # type: ignore[arg-type]


def test_cross_hire_lifecycle_margin_and_not_fleet(seeded: Store, actor: str) -> None:
    assets_before = seeded.fetch_one("SELECT COUNT(*) AS n FROM assets")
    assert assets_before is not None
    with seeded.transaction() as conn:
        conn.execute(
            "INSERT INTO shop_settings(id, name, timezone, currency, tax_percent, "
            "terms_days, updated_at) VALUES (1, 'Shop', 'Africa/Cairo', 'EGP', 0, 0, "
            "'2026-01-01T00:00:00Z')"
        )
    created = _create(seeded, actor)
    assert created["status"] == "planned"
    assert created["margin_cents"] == 2_500
    assert created["vendor_code"] == "ACME"
    assert created["customer_code"] == "CUST-1"
    # Due 2026-02-04T07:00Z is 09:00 in Cairo, labelled with its zone.
    assert created["supplier_return_due_local"] == "2026-02-04 09:00"
    assert created["timezone"] == "Africa/Cairo"
    assets_after = seeded.fetch_one("SELECT COUNT(*) AS n FROM assets")
    assert assets_after == assets_before

    received = receive_cross_hire(seeded, actor, int(created["id"]))  # type: ignore[arg-type]
    assert received["status"] == "on_hire"
    overdue = list_cross_hires(seeded, overdue=True, as_of=at(days=3))
    assert [row["id"] for row in overdue] == [created["id"]]
    assert overdue[0]["overdue"] == 1

    returned = return_cross_hire(seeded, actor, int(created["id"]), at=at(days=2))  # type: ignore[arg-type]
    assert returned["status"] == "returned"
    assert returned["returned_to_supplier_at"] == "2026-02-04T09:00:00Z"
    assert list_cross_hires(seeded, overdue=True, as_of=at(days=3)) == []
    audits = seeded.fetch_all(
        "SELECT action FROM audit_log WHERE entity = 'cross_hire' ORDER BY id"
    )
    assert [row["action"] for row in audits] == [
        "cross_hire.create",
        "cross_hire.receive",
        "cross_hire.return",
    ]


def test_cross_hire_refusals(seeded: Store, actor: str) -> None:
    created = _create(seeded, actor)
    with pytest.raises(ConflictError) as duplicate:
        _create(seeded, actor)
    assert duplicate.value.code == "duplicate_supplier_ref"
    with pytest.raises(StateError):
        return_cross_hire(seeded, actor, int(created["id"]))  # type: ignore[arg-type]
    receive_cross_hire(seeded, actor, int(created["id"]))  # type: ignore[arg-type]
    with pytest.raises(StateError):
        cancel_cross_hire(seeded, actor, int(created["id"]))  # type: ignore[arg-type]

    with pytest.raises(ValidationError) as window:
        _create(
            seeded,
            actor,
            supplier_ref="SUP-10",
            starts_at=at(days=10),
            supplier_return_due_at=at(days=11),
        )
    assert window.value.code == "bad_window"

    deactivate_vendor(seeded, actor, "ACME")
    with pytest.raises(StateError) as inactive:
        _create(seeded, actor, supplier_ref="SUP-11")
    assert inactive.value.code == "vendor_inactive"


def test_cross_hire_read_error_is_not_empty(seeded: Store, actor: str) -> None:
    _create(seeded, actor)
    seeded.connection.execute("DROP TABLE cross_hires")
    with pytest.raises(EnvironmentError_) as failure:
        list_cross_hires(seeded)
    assert failure.value.code == "cross_hire_read_failed"
    assert failure.value.exit_status == 2
    with pytest.raises(EnvironmentError_):
        get_cross_hire(seeded, 1)


def test_cross_hire_cli_money_and_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    cli_ok(db, capsys, "vendor", "create", "--code", "ACME", "--name", "Acme Hire")
    reservation = cli_ok(
        db,
        capsys,
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--asset",
        "DRILL-1",
        "--from",
        "2026-02-02T09:00:00Z",
        "--to",
        "2026-02-04T09:00:00Z",
    )
    created = cli_ok(
        db,
        capsys,
        "cross-hire",
        "create",
        "--vendor",
        "ACME",
        "--reservation",
        str(reservation["id"]),
        "--description",
        "Supplier drill",
        "--starts-at",
        "2026-02-02T08:00:00Z",
        "--supplier-return-due",
        "2026-02-04T07:00:00Z",
        "--supplier-cost",
        "75",
        "--customer-charge",
        "100",
        "--supplier-ref",
        "SUP-1",
    )
    # JSON keeps exact integer cents; text rendering shows 75 as 75.00.
    assert created["supplier_cost_cents"] == 7_500
    assert created["customer_charge_cents"] == 10_000
    assert created["margin_cents"] == 2_500
    from kitward.cli import main

    assert main(["--db", db, "cross-hire", "show", str(created["id"])]) == 0
    assert "supplier_cost_cents: 75.00" in capsys.readouterr().out
    listed = cli_ok(
        db, capsys, "cross-hire", "list", "--overdue", "--as-of", "2026-02-05T09:00:00Z"
    )
    assert [row["id"] for row in listed] == [created["id"]]
