from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from conftest import (
    cli_ok,
    ensure_depot_category,
    insert_asset,
    insert_customer,
    insert_reservation,
    raises_code,
    run_cli_json,
)
from kitward import authorized_pickup, operator_commands, rentals
from kitward.errors import EnvironmentError_, NotFoundError, StateError
from kitward.store import Store

UTC = timezone.utc
START = datetime(2026, 1, 5, 9, 0, tzinfo=UTC)


def seed_reservation(store: Store) -> int:
    customer_id = insert_customer(store, "CUST-1")
    depot_id, category_id = ensure_depot_category(store)
    asset_id = insert_asset(
        store,
        "DRILL-1",
        depot_id,
        category_id,
        daily_rate_cents=2_500,
        deposit_cents=10_000,
        replacement_cents=45_000,
    )
    return insert_reservation(
        store,
        customer_id,
        [(asset_id, 2_500)],
        starts_at="2026-01-05T09:00:00Z",
        ends_at="2026-01-07T09:00:00Z",
        quoted_cents=5_000,
    )


def test_register_check_and_expiry_in_user_timezone(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    added = authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "driving_licence", "2026-01-05"
    )
    assert added["expired"] is True  # judged today, long after the fixture date
    listed = authorized_pickup.list_pickup_persons(
        store, "CUST-1", at="2026-01-05T22:30:00Z", timezone="UTC"
    )
    assert [(p["name"], p["expired"]) for p in listed] == [("Sam Driver", False)]
    # Same instant is already 2026-01-06 in Cairo: the document has expired.
    cairo = authorized_pickup.check_pickup(
        store, "CUST-1", "sam  driver", at="2026-01-05T22:30:00Z", timezone="Africa/Cairo"
    )
    assert cairo["authorized"] is False
    assert cairo["reason"] == "id_expired"
    assert cairo["checked_on"] == "2026-01-06"
    ok = authorized_pickup.check_pickup(
        store, "CUST-1", "Sam Driver", at=START, timezone="Africa/Cairo"
    )
    assert ok["authorized"] is True and ok["reason"] == "ok"


def test_unknown_customer_is_error_not_empty(store: Store) -> None:
    with raises_code(NotFoundError, "customer_not_found"):
        authorized_pickup.list_pickup_persons(store, "NOPE-1")
    insert_customer(store, "CUST-1")
    empty = authorized_pickup.check_pickup(store, "CUST-1", "Anyone", at=START)
    assert empty["reason"] == "no_pickup_registered" and empty["authorized"] is False


def test_checkout_gate_refuses_missing_wrong_and_expired(store: Store, actor: str) -> None:
    reservation_id = seed_reservation(store)
    authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "national_id", "2027-03-01"
    )
    with raises_code(StateError, "pickup_required"):
        rentals.checkout(store, actor, reservation_id, START)
    with raises_code(StateError, "pickup_not_authorized"):
        rentals.checkout(store, actor, reservation_id, START, pickup_name="Stranger")
    rental = rentals.checkout(store, actor, reservation_id, START, pickup_name="sam driver")
    assert rental["pickup"]["authorized"] is True
    assert rental["pickup"]["id_kind"] == "national_id"


def test_checkout_refuses_expired_document(store: Store, actor: str) -> None:
    reservation_id = seed_reservation(store)
    authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "passport", "2026-01-04"
    )
    with raises_code(StateError, "pickup_id_expired"):
        rentals.checkout(store, actor, reservation_id, START, pickup_name="Sam Driver")


def test_checkout_without_register_proceeds_flagged(store: Store, actor: str) -> None:
    reservation_id = seed_reservation(store)
    rental = rentals.checkout(store, actor, reservation_id, START)
    assert rental["pickup"]["reason"] == "no_pickup_registered"
    assert rental["pickup"]["authorized"] is False


def test_renewal_supersedes_and_removal_revokes(store: Store, actor: str) -> None:
    insert_customer(store, "CUST-1")
    authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "driving_licence", "2026-01-04"
    )
    authorized_pickup.add_pickup_person(
        store, actor, "CUST-1", "Sam Driver", "driving_licence", "2028-01-04"
    )
    listed = authorized_pickup.list_pickup_persons(store, "CUST-1", at=START)
    assert len(listed) == 1 and listed[0]["id_expires_on"] == "2028-01-04"
    removed = authorized_pickup.remove_pickup_person(store, actor, "CUST-1", "sam driver")
    assert removed["removed"] is True
    assert authorized_pickup.list_pickup_persons(store, "CUST-1", at=START) == []
    with raises_code(NotFoundError, "pickup_not_found"):
        authorized_pickup.remove_pickup_person(store, actor, "CUST-1", "Sam Driver")


def test_unreadable_record_is_read_error_not_empty(store: Store, actor: str) -> None:
    customer_id = insert_customer(store, "CUST-1")
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, 'customer', ?, 'not json', '2026-01-01T00:00:00Z')",
        (actor, authorized_pickup.ADDED_ACTION, customer_id),
    )
    with raises_code(EnvironmentError_, "pickup_read_failed"):
        authorized_pickup.list_pickup_persons(store, "CUST-1", at=START)
    with raises_code(EnvironmentError_, "pickup_read_failed"):
        authorized_pickup.check_pickup(store, "CUST-1", "Sam Driver", at=START)


def test_cli_pickup_commands_and_checkout_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = str(tmp_path / "kitward.db")
    cli_ok(db, capsys, "init")
    cli_ok(db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot")
    cli_ok(db, capsys, "category", "add", "--code", "TOOLS", "--name", "Power tools")
    cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        "DRILL-1",
        "--name",
        "Rotary drill",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "25.00",
        "--deposit",
        "100.00",
        "--replacement",
        "450.00",
    )
    cli_ok(db, capsys, "customer", "add", "--code", "CUST-1", "--name", "Example Customer")
    added = cli_ok(
        db,
        capsys,
        "customer",
        "pickup-add",
        "CUST-1",
        "--name",
        "Sam Driver",
        "--id-kind",
        "driving_licence",
        "--id-expires",
        "2027-03-01",
    )
    assert added["name"] == "Sam Driver"
    code, checked = run_cli_json(
        db,
        capsys,
        "customer",
        "pickup-check",
        "CUST-1",
        "--name",
        "Stranger",
        "--at",
        "2026-01-05T09:00:00Z",
    )
    assert code == 1 and checked["reason"] == "not_authorized"
    cli_ok(
        db,
        capsys,
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-01-05T09:00:00Z",
        "--to",
        "2026-01-07T09:00:00Z",
        "--asset",
        "DRILL-1",
    )
    cli_ok(db, capsys, "reservation", "confirm", "1")
    code, refused = run_cli_json(
        db, capsys, "rental", "checkout", "1", "--at", "2026-01-05T09:00:00Z"
    )
    assert code == 1 and refused["error"] == "pickup_required"
    rental = cli_ok(
        db,
        capsys,
        "rental",
        "checkout",
        "1",
        "--at",
        "2026-01-05T09:00:00Z",
        "--pickup",
        "Sam Driver",
        "--timezone",
        "Africa/Cairo",
    )
    assert rental["pickup"]["authorized"] is True
    assert rental["pickup"]["timezone"] == "Africa/Cairo"


def test_pickup_list_is_not_a_viewer_read() -> None:
    # pickup-list shows id_reference; viewers fail closed on it and use
    # pickup-check, which never exposes the reference.
    assert operator_commands._is_read("customer", "pickup-list") is False
    assert operator_commands._is_read("customer", "pickup-check") is True
