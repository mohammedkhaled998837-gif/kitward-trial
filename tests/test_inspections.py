"""Inspections: pass/fail effects on asset status and rental linkage.

Split from test_upkeep.py; the yard fixture and SQL seed helpers stay
there and are imported so the seeding is defined exactly once.
"""

from __future__ import annotations

import pytest

from kitward.errors import NotFoundError, ValidationError
from kitward.inspections import list_inspections, record_inspection
from kitward.store import Store
from test_upkeep import asset_row, at, seed_asset, seed_booking, seed_rental, yard

__all__ = ["yard"]


def test_inspection_pass_leaves_status_alone(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    inspection = record_inspection(store, actor, "EXC-1", "pass", note="all good")
    assert inspection["asset_code"] == "EXC-1"
    assert inspection["result"] == "pass"
    assert inspection["damage_cents"] == 0
    assert inspection["rental_id"] is None
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_inspection_pass_may_record_damage(store: Store, actor: str, yard: dict[str, int]) -> None:
    inspection = record_inspection(
        store, actor, "EXC-1", "pass", damage_cents=2500, note="scratched paint"
    )
    assert inspection["damage_cents"] == 2500
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_inspection_fail_takes_asset_off_hire(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    inspection = record_inspection(
        store, actor, "EXC-1", "fail", damage_cents=90000, note="bent track frame"
    )
    assert inspection["result"] == "fail"
    assert inspection["damage_cents"] == 90000
    assert asset_row(store, "EXC-1")["status"] == "maintenance"
    # A later pass does not by itself return the asset to service.
    record_inspection(store, actor, "EXC-1", "pass")
    assert asset_row(store, "EXC-1")["status"] == "maintenance"


@pytest.mark.parametrize("status", ["retired", "lost"])
def test_inspection_fail_keeps_retired_and_lost_status(
    store: Store, actor: str, yard: dict[str, int], status: str
) -> None:
    seed_asset(store, "OLD-1", yard["north"], yard["category"], status=status)
    record_inspection(store, actor, "OLD-1", "fail", damage_cents=1000)
    assert asset_row(store, "OLD-1")["status"] == status


def test_inspection_validation(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "maybe")
    assert caught.value.code == "bad_choice"
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "fail", damage_cents=-1)
    assert caught.value.code == "bad_money"
    with pytest.raises(NotFoundError) as caught:
        record_inspection(store, actor, "NOPE", "pass")
    assert caught.value.code == "asset_not_found"
    with pytest.raises(NotFoundError) as caught:
        record_inspection(store, actor, "EXC-1", "pass", rental_id=9999)
    assert caught.value.code == "rental_not_found"


def test_inspection_linked_to_rental(store: Store, actor: str, yard: dict[str, int]) -> None:
    reservation_id = seed_booking(store, yard["excavator"], at(2), at(4), status="fulfilled")
    rental_id = seed_rental(store, reservation_id)
    inspection = record_inspection(
        store, actor, "EXC-1", "fail", damage_cents=12000, rental_id=rental_id
    )
    assert inspection["rental_id"] == rental_id
    assert [row["id"] for row in list_inspections(store, rental_id=rental_id)] == [inspection["id"]]


def test_inspection_rental_must_include_asset(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    reservation_id = seed_booking(store, yard["generator"], at(2), at(4), status="fulfilled")
    rental_id = seed_rental(store, reservation_id)
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "pass", rental_id=rental_id)
    assert caught.value.code == "rental_asset_mismatch"
    assert list_inspections(store) == []


def test_list_inspections_filters(store: Store, actor: str, yard: dict[str, int]) -> None:
    first = record_inspection(store, actor, "EXC-1", "pass")
    second = record_inspection(store, actor, "GEN-1", "fail")
    third = record_inspection(store, actor, "EXC-1", "fail")
    assert [row["id"] for row in list_inspections(store)] == [
        first["id"],
        second["id"],
        third["id"],
    ]
    assert [row["id"] for row in list_inspections(store, asset_code="EXC-1")] == [
        first["id"],
        third["id"],
    ]
    assert list_inspections(store, rental_id=4242) == []
    with pytest.raises(NotFoundError) as caught:
        list_inspections(store, asset_code="NOPE")
    assert caught.value.code == "asset_not_found"


def test_inspection_huge_inputs_refused(store: Store, actor: str, yard: dict[str, int]) -> None:
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "fail", damage_cents=10**30)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "pass", rental_id=10**30)
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        list_inspections(store, rental_id=10**30)
    assert caught.value.code == "bad_int"
    assert list_inspections(store) == []
    assert asset_row(store, "EXC-1")["status"] == "available"


def test_inspection_absurd_digit_counts_refused_typed(
    store: Store, actor: str, yard: dict[str, int]
) -> None:
    huge = 10**5000
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "fail", damage_cents=-huge)
    assert caught.value.code == "bad_money"
    with pytest.raises(ValidationError) as caught:
        record_inspection(store, actor, "EXC-1", "pass", rental_id=huge)
    assert caught.value.code == "bad_int"
    with pytest.raises(ValidationError) as caught:
        list_inspections(store, rental_id=huge)
    assert caught.value.code == "bad_int"
    assert list_inspections(store) == []
    assert asset_row(store, "EXC-1")["status"] == "available"
