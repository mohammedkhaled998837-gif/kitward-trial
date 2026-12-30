"""Keys/accessories register: definitions, issue/return, missing settle."""

from __future__ import annotations

from pathlib import Path

import pytest

from conftest import charges_for, raises_code, seed_fleet
from kitward import accessories
from kitward.cli import main
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError
from kitward.render import render_text
from kitward.store import Store

CREATED = "2026-12-01T09:00:00Z"


def make_rental(store: Store, *, returned: bool = False) -> int:
    """Rental 1 for GEN-1 (asset 1), out unless ``returned``."""
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
            "quoted_cents, deposit_cents, created_at) VALUES "
            "(1, 1, '2026-12-02T09:00:00Z', '2026-12-04T09:00:00Z', 'fulfilled', "
            "20000, 50000, ?)",
            (CREATED,),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (1, 1, 10000, 50000)"
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (1, 1, "
            "'2026-12-02T09:00:00Z', '2026-12-04T09:00:00Z', ?, ?, 50000, ?)",
            (
                "2026-12-04T09:00:00Z" if returned else None,
                "returned" if returned else "out",
                CREATED,
            ),
        )
    return 1


def define_keys(store: Store, actor: str) -> None:
    accessories.define_accessory(
        store,
        actor,
        name="ignition key",
        category_code="POWER",
        quantity=2,
        missing_charge_cents=7500,
    )
    accessories.define_accessory(
        store,
        actor,
        name="cable",
        asset_code="GEN-1",
        quantity=1,
        missing_charge_cents=3000,
    )


def test_category_definition_inherited_and_asset_override(store: Store, actor: str) -> None:
    seed_fleet(store)
    define_keys(store, actor)
    rows = accessories.list_accessories(store, asset_code="GEN-1")
    assert [(r["name"], r["quantity"], r["scope_type"]) for r in rows] == [
        ("cable", 1, "asset"),
        ("ignition key", 2, "category"),
    ]
    # Asset redefinition overrides the category count; quantity 0 removes.
    accessories.define_accessory(
        store,
        actor,
        name="Ignition Key",
        asset_code="GEN-1",
        quantity=1,
        missing_charge_cents=9000,
    )
    rows = accessories.list_accessories(store, asset_code="GEN-1")
    key = next(r for r in rows if r["name"].lower() == "ignition key")
    assert (key["quantity"], key["missing_charge_cents"]) == (1, 9000)
    accessories.define_accessory(store, actor, name="cable", asset_code="GEN-1", quantity=0)
    assert [r["name"] for r in accessories.list_accessories(store, asset_code="GEN-1")] == [
        "Ignition Key"
    ]
    with raises_code(NotFoundError, "not_found"):
        accessories.list_accessories(store, asset_code="NOPE-1")


def test_issue_and_return_flow_with_caps(store: Store, actor: str) -> None:
    seed_fleet(store)
    define_keys(store, actor)
    rental_id = make_rental(store)
    status = accessories.issue_accessory(store, actor, rental_id, "GEN-1", "ignition key", 2)
    status = accessories.issue_accessory(store, actor, rental_id, "GEN-1", "cable")
    assert status["outstanding_count"] == 3
    assert status["warning"] is None  # still out: nothing is missing yet
    with raises_code(ConflictError, "accessory_over_issue"):
        accessories.issue_accessory(store, actor, rental_id, "GEN-1", "cable")
    with raises_code(NotFoundError, "accessory_not_defined"):
        accessories.issue_accessory(store, actor, rental_id, "GEN-1", "spare tyre")
    status = accessories.return_accessory(store, actor, rental_id, "GEN-1", "ignition key", 2)
    assert status["outstanding_count"] == 1
    with raises_code(ConflictError, "accessory_over_return"):
        accessories.return_accessory(store, actor, rental_id, "GEN-1", "ignition key")


def test_missing_warning_then_late_return_settles_clean(store: Store, actor: str) -> None:
    seed_fleet(store)
    define_keys(store, actor)
    rental_id = make_rental(store)
    accessories.issue_accessory(store, actor, rental_id, "GEN-1", "ignition key", 2)
    accessories.return_accessory(store, actor, rental_id, "GEN-1", "ignition key", 1)
    with store.transaction() as conn:
        conn.execute(
            "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = 1",
            ("2026-12-04T09:00:00Z",),
        )
    status = accessories.accessory_status(store, rental_id)
    assert status["outstanding_count"] == 1
    assert status["potential_charge_cents"] == 7500
    assert status["warning"] is not None and "75.00" in status["warning"]
    # Settle without charging only reports; the key can still come back.
    reported = accessories.settle_accessories(store, actor, rental_id)
    assert reported["settled"] is False and reported["charged_cents"] == 0
    accessories.return_accessory(store, actor, rental_id, "GEN-1", "ignition key", 1)
    settled = accessories.settle_accessories(store, actor, rental_id)
    assert settled["settled"] is True and settled["charged_cents"] == 0
    assert charges_for(store, rental_id) == []
    with raises_code(ConflictError, "accessories_settled"):
        accessories.settle_accessories(store, actor, rental_id, charge_missing=True)


def test_missing_charge_posted_once_at_defined_amount(store: Store, actor: str) -> None:
    seed_fleet(store)
    define_keys(store, actor)
    rental_id = make_rental(store)
    accessories.issue_accessory(store, actor, rental_id, "GEN-1", "ignition key", 2)
    accessories.issue_accessory(store, actor, rental_id, "GEN-1", "cable")
    with store.transaction() as conn:
        conn.execute(
            "UPDATE rentals SET status = 'returned', returned_at = ? WHERE id = 1",
            ("2026-12-04T09:00:00Z",),
        )
    with raises_code(ConflictError, "rental_not_out"):
        accessories.issue_accessory(store, actor, rental_id, "GEN-1", "cable")
    settled = accessories.settle_accessories(store, actor, rental_id, charge_missing=True)
    # Hand calculation: 2 keys x 75.00 + 1 cable x 30.00 = 180.00.
    assert settled["charged_cents"] == 18000
    assert [(c["kind"], c["amount_cents"]) for c in charges_for(store, rental_id)] == [
        ("other", 18000)
    ]
    assert "180.00" in render_text(settled)
    with raises_code(ConflictError, "accessories_settled"):
        accessories.settle_accessories(store, actor, rental_id, charge_missing=True)
    assert len(charges_for(store, rental_id)) == 1


def test_unreadable_marker_is_read_error_not_empty(store: Store, actor: str) -> None:
    seed_fleet(store)
    define_keys(store, actor)
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, 'accessory.issued', 'rental', 1, 'not json', ?)",
            (actor, CREATED),
        )
    with raises_code(EnvironmentError_, "accessory_read_failed"):
        accessories.list_accessories(store, asset_code="GEN-1")
    with raises_code(NotFoundError, "not_found"):
        accessories.accessory_status(store, 999)


def test_cli_define_list_status_and_missing_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    with Store.open(db) as store:
        seed_fleet(store)
        make_rental(store, returned=True)

    def run(*args: str) -> tuple[int, str, str]:
        code = main(["--db", db, "--actor", "clerk", *args])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    code, out, _ = run(
        "accessory",
        "define",
        "--category",
        "POWER",
        "--name",
        "ignition key",
        "--quantity",
        "2",
        "--missing-charge",
        "75",
    )
    assert code == 0 and "75.00" in out
    code, out, _ = run("accessory", "list", "--asset", "GEN-1")
    assert code == 0 and "ignition key" in out and "75.00" in out
    # Rental already returned with nothing issued: checklist is clean.
    code, out, _ = run("accessory", "status", "1")
    assert code == 0
    code, _, err = run("accessory", "status", "999")
    assert code == 1 and "not_found" in err
    code, _, err = run("accessory", "define", "--name", "key")
    assert code == 2 and "bad_accessory_scope" in err
