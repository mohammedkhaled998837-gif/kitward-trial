"""Lost-property register: finds in returned equipment and their life."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from conftest import cli_ok, insert_returned_rental, raises_code, run_cli_json, seed_cli, seed_fleet
from kitward import lost_property
from kitward.errors import EnvironmentError_, NotFoundError, StateError, ValidationError
from kitward.store import Store

FOUND = "2027-03-01T01:30:00+02:00"  # 2027-02-28 23:30 UTC, Cairo morning


@pytest.fixture()
def shop(store: Store) -> Store:
    seed_fleet(store)
    insert_returned_rental(
        store,
        10,
        1,
        [1],
        checked_out_at="2027-02-25T09:00:00Z",
        due_at="2027-02-27T09:00:00Z",
        deposit_held_cents=50000,
    )
    return store


def record(store: Store, **overrides: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "rental_id": 10,
        "asset_code": "GEN-1",
        "found_at": FOUND,
        "timezone_name": "Africa/Cairo",
    }
    kwargs.update(overrides)
    return lost_property.record_item(
        store, "tester", "Black phone in cab", "Office safe, shelf 2", **kwargs
    )


def test_record_links_rental_asset_customer_and_shows_local_time(shop: Store) -> None:
    item = record(shop)
    assert item["id"] == 1
    assert item["status"] == "held"
    assert item["rental_id"] == 10
    assert item["asset_code"] == "GEN-1"
    assert item["customer_code"] == "CUST-1"  # derived from the rental
    assert item["found_at"] == "2027-02-28T23:30:00Z"
    assert item["found_at_local"] == "2027-03-01 01:30 Africa/Cairo"
    # +90 days, and Cairo is on summer time (+03) by then.
    assert item["hold_until_local"] == "2027-05-30 02:30 Africa/Cairo"
    assert item["recorded_by"] == "tester"


def test_search_and_filters(shop: Store) -> None:
    record(shop)
    lost_property.record_item(
        shop, "tester", "Work gloves", "Yard bin", customer_code="CUST-2", found_at=FOUND
    )
    assert len(lost_property.list_items(shop)) == 2
    assert [i["description"] for i in lost_property.list_items(shop, query="PHONE")] == [
        "Black phone in cab"
    ]
    assert len(lost_property.list_items(shop, status="held")) == 2
    assert lost_property.list_items(shop, status="returned") == []
    assert len(lost_property.list_items(shop, customer_code="CUST-2")) == 1
    assert len(lost_property.list_items(shop, rental_id=10)) == 1
    # An unknown filter is an error, never an empty-looking register.
    with raises_code(NotFoundError, "customer_not_found"):
        lost_property.list_items(shop, customer_code="NOPE")
    with raises_code(NotFoundError, "rental_not_found"):
        lost_property.list_items(shop, rental_id=999)


def test_return_to_owner_and_terminal_state(shop: Store) -> None:
    item = record(shop)
    returned = lost_property.return_item(
        shop,
        "tester",
        item["id"],
        returned_to="Alpha Builders driver",
        at="2027-03-05T10:00:00+02:00",
        timezone_name="Africa/Cairo",
    )
    assert returned["status"] == "returned"
    assert returned["returned_to"] == "Alpha Builders driver"
    assert returned["resolved_at_local"] == "2027-03-05 10:00 Africa/Cairo"
    # The record stays; a second resolution is refused.
    assert lost_property.show_item(shop, item["id"])["status"] == "returned"
    with raises_code(StateError, "item_resolved"):
        lost_property.return_item(shop, "tester", item["id"], returned_to="Again")


def test_disposal_needs_hold_period_and_named_approval(shop: Store) -> None:
    item = record(shop, hold_days=30)
    with raises_code(StateError, "hold_not_expired"):
        lost_property.dispose_item(
            shop,
            "tester",
            item["id"],
            approved_by="Shop manager",
            disposition="donated",
            at="2027-03-15T10:00:00+02:00",
        )
    disposed = lost_property.dispose_item(
        shop,
        "tester",
        item["id"],
        approved_by="Shop manager",
        disposition="donated",
        at="2027-04-01T10:00:00+02:00",
    )
    assert disposed["status"] == "disposed"
    assert disposed["approved_by"] == "Shop manager"
    # Never deleted: still listed with its approval.
    listed = lost_property.list_items(shop, status="disposed")
    assert [entry["id"] for entry in listed] == [item["id"]]


def test_bad_links_are_refused_with_nothing_written(shop: Store) -> None:
    with raises_code(ValidationError, "asset_not_on_rental"):
        record(shop, asset_code="DRILL-1")
    with raises_code(ValidationError, "customer_mismatch"):
        record(shop, customer_code="CUST-2")
    with raises_code(NotFoundError, "rental_not_found"):
        record(shop, rental_id=999, asset_code=None)
    assert lost_property.list_items(shop) == []


def test_unreadable_marker_is_a_read_error_not_empty(shop: Store) -> None:
    record(shop)
    with shop.transaction():
        shop.audit("tester", lost_property.RECORDED_ACTION, "lost_property", 99, "not json")
    with raises_code(EnvironmentError_, "lost_property_read_failed"):
        lost_property.list_items(shop)


def test_cli_record_list_return(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    item = cli_ok(
        db,
        capsys,
        "lost-property",
        "record",
        "--description",
        "Keys on a ring",
        "--storage-location",
        "Counter drawer",
        "--asset",
        "DRILL-1",
        "--customer",
        "CUST-1",
        "--found-at",
        FOUND,
        "--timezone",
        "Africa/Cairo",
    )
    assert item["status"] == "held"
    assert item["found_at_local"] == "2027-03-01 01:30 Africa/Cairo"
    listed = cli_ok(db, capsys, "lost-property", "list", "--query", "keys")
    assert [entry["id"] for entry in listed] == [item["id"]]
    code, document = run_cli_json(
        db,
        capsys,
        "lost-property",
        "dispose",
        str(item["id"]),
        "--approved-by",
        "Manager",
        "--disposition",
        "binned",
        "--at",
        "2027-03-02T10:00:00+02:00",
    )
    assert code == 1
    assert document["error"] == "hold_not_expired"
    returned = cli_ok(
        db,
        capsys,
        "lost-property",
        "return",
        str(item["id"]),
        "--returned-to",
        "Example Customer",
        "--at",
        "2027-03-03T10:00:00+02:00",
    )
    assert returned["status"] == "returned"
