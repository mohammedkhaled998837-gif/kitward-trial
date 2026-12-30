"""Depot stocktake: expected vs seen, discrepancies, audit marking."""

from __future__ import annotations

import pytest

from conftest import audit_actions, insert_asset, insert_depot, seed_fleet
from kitward import stocktake
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def test_clean_count_matches_everything_expected(fleet: Store) -> None:
    result = stocktake.stocktake(fleet, "NORTH", ["GEN-2", "GEN-1"])

    assert result["depot_code"] == "NORTH"
    assert result["depot_name"] == "North depot"
    assert result["depot_active"] is True
    assert [entry["code"] for entry in result["expected"]] == ["GEN-1", "GEN-2"]
    assert [entry["code"] for entry in result["seen"]] == ["GEN-1", "GEN-2"]
    assert [entry["code"] for entry in result["matched"]] == ["GEN-1", "GEN-2"]
    assert result["missing"] == []
    assert result["unexpected"] == []
    assert result["expected_count"] == 2
    assert result["seen_count"] == 2
    assert result["matched_count"] == 2
    assert result["missing_count"] == 0
    assert result["unexpected_count"] == 0
    assert result["expected_by_status"] == {"available": 2, "maintenance": 0}
    assert result["seen_by_status"] == {
        "available": 2,
        "maintenance": 0,
        "retired": 0,
        "lost": 0,
    }
    assert result["missing_by_status"] == {"available": 0, "maintenance": 0}
    assert result["clean"] is True


def test_missing_and_unexpected_from_another_depot(fleet: Store) -> None:
    result = stocktake.stocktake(fleet, "NORTH", ["GEN-1", "DRILL-1"])

    assert [entry["code"] for entry in result["matched"]] == ["GEN-1"]
    assert result["missing"] == [
        {
            "code": "GEN-2",
            "name": "Generator 9kW",
            "status": "available",
            "depot_code": "NORTH",
        }
    ]
    assert result["unexpected"] == [
        {
            "code": "DRILL-1",
            "name": "Rotary drill",
            "status": "available",
            "depot_code": "SOUTH",
            "reason": "other_depot",
        }
    ]
    assert result["clean"] is False


def test_maintenance_is_expected_retired_and_lost_are_not(fleet: Store) -> None:
    insert_asset(fleet, "PUMP-1", 1, 1, status="maintenance")
    insert_asset(fleet, "OLD-1", 1, 1, status="retired")
    insert_asset(fleet, "GONE-1", 1, 1, status="lost")

    result = stocktake.stocktake(fleet, "NORTH", ["GEN-1", "GEN-2", "OLD-1", "GONE-1"])

    assert [entry["code"] for entry in result["expected"]] == ["GEN-1", "GEN-2", "PUMP-1"]
    assert [entry["code"] for entry in result["missing"]] == ["PUMP-1"]
    assert [(entry["code"], entry["reason"]) for entry in result["unexpected"]] == [
        ("GONE-1", "lost"),
        ("OLD-1", "retired"),
    ]
    assert result["expected_by_status"] == {"available": 2, "maintenance": 1}
    assert result["missing_by_status"] == {"available": 0, "maintenance": 1}
    assert result["seen_by_status"] == {
        "available": 2,
        "maintenance": 0,
        "retired": 1,
        "lost": 1,
    }
    assert result["clean"] is False


def test_empty_count_reports_everything_missing(fleet: Store) -> None:
    result = stocktake.stocktake(fleet, "SOUTH", [])

    assert [entry["code"] for entry in result["missing"]] == ["DRILL-1", "SAW-1"]
    assert result["seen"] == []
    assert result["seen_count"] == 0
    assert result["clean"] is False


def test_empty_depot_is_clean(fleet: Store) -> None:
    insert_depot(fleet, "EAST")

    result = stocktake.stocktake(fleet, "EAST", [])

    assert result["expected"] == []
    assert result["expected_count"] == 0
    assert result["clean"] is True


def test_stocktake_writes_nothing(fleet: Store) -> None:
    stocktake.stocktake(fleet, "NORTH", ["GEN-1"])
    stocktake.fleet_stocktake(fleet, {"NORTH": ["GEN-1"], "SOUTH": []})

    assert fleet.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == {"n": 0}


def test_unknown_depot_and_unknown_asset_are_typed(fleet: Store) -> None:
    with pytest.raises(NotFoundError) as caught:
        stocktake.stocktake(fleet, "WEST", [])
    assert caught.value.code == "depot_not_found"
    assert caught.value.exit_status == 1

    with pytest.raises(NotFoundError) as caught:
        stocktake.stocktake(fleet, "NORTH", ["GEN-1", "NOPE-1", "NOPE-2"])
    assert caught.value.code == "asset_not_found"
    assert "NOPE-1" in caught.value.message
    assert "NOPE-2" in caught.value.message


@pytest.mark.parametrize(
    "seen,code",
    [
        (["GEN-1", "GEN-1"], "duplicate_asset"),
        (["GEN-1", " GEN-1 "], "duplicate_asset"),
        ("GEN-1", "bad_codes"),
        (None, "bad_codes"),
        (42, "bad_codes"),
        (["GEN-1", 42], "blank"),
        ([""], "blank"),
        (["bad code!"], "bad_code"),
    ],
)
def test_bad_seen_codes_are_refused(fleet: Store, seen: object, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        stocktake.stocktake(fleet, "NORTH", seen)  # type: ignore[arg-type]
    assert caught.value.code == code
    assert caught.value.exit_status == 2


def test_record_stocktake_marks_verified_in_audit(fleet: Store, actor: str) -> None:
    result = stocktake.record_stocktake(fleet, actor, "NORTH", ["GEN-1", "DRILL-1"])

    assert result["recorded"] is True
    assert result["clean"] is False
    assert audit_actions(fleet, "depot", 1) == ["stocktake.record"]
    row = fleet.fetch_one("SELECT actor, detail FROM audit_log WHERE action = 'stocktake.record'")
    assert row is not None
    assert row["actor"] == actor
    assert row["detail"] == (
        "expected 2, seen 2, matched 1 (GEN-1), missing 1 (GEN-2), unexpected 1 (DRILL-1)"
    )


def test_record_clean_stocktake_detail(fleet: Store, actor: str) -> None:
    stocktake.record_stocktake(fleet, actor, "SOUTH", ["SAW-1", "DRILL-1"])

    row = fleet.fetch_one("SELECT detail FROM audit_log WHERE action = 'stocktake.record'")
    assert row is not None
    assert row["detail"] == (
        "expected 2, seen 2, matched 2 (DRILL-1, SAW-1), missing 0 (none), unexpected 0 (none)"
    )


def test_record_refusals_write_no_audit(fleet: Store, actor: str) -> None:
    with pytest.raises(NotFoundError):
        stocktake.record_stocktake(fleet, actor, "NORTH", ["NOPE-1"])
    with pytest.raises(ValidationError) as caught:
        stocktake.record_stocktake(fleet, "  ", "NORTH", ["GEN-1"])
    assert caught.value.code == "blank"
    with pytest.raises(NotFoundError):
        stocktake.record_stocktake(fleet, actor, "WEST", [])

    assert fleet.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == {"n": 0}


def test_fleet_stocktake_reports_each_depot(fleet: Store) -> None:
    insert_depot(fleet, "EAST")

    result = stocktake.fleet_stocktake(fleet, {"SOUTH": ["DRILL-1", "SAW-1"], "NORTH": ["GEN-1"]})

    assert [depot["depot_code"] for depot in result["depots"]] == ["NORTH", "SOUTH"]
    assert result["uncounted_depots"] == ["EAST"]
    assert result["complete"] is False
    assert result["clean"] is False
    assert result["totals"] == {
        "depots_counted": 2,
        "expected_count": 4,
        "seen_count": 3,
        "matched_count": 3,
        "missing_count": 1,
        "unexpected_count": 0,
        "clean_depots": 1,
        "discrepancy_depots": 1,
    }


def test_fleet_stocktake_complete_and_clean(fleet: Store) -> None:
    result = stocktake.fleet_stocktake(
        fleet, {"NORTH": ["GEN-1", "GEN-2"], "SOUTH": ["DRILL-1", "SAW-1"]}
    )

    assert result["uncounted_depots"] == []
    assert result["complete"] is True
    assert result["clean"] is True
    assert result["totals"]["clean_depots"] == 2
    assert result["totals"]["discrepancy_depots"] == 0


def test_fleet_stocktake_refuses_asset_seen_twice(fleet: Store) -> None:
    with pytest.raises(ValidationError) as caught:
        stocktake.fleet_stocktake(fleet, {"NORTH": ["DRILL-1"], "SOUTH": ["DRILL-1"]})
    assert caught.value.code == "duplicate_asset"
    assert "DRILL-1" in caught.value.message


def test_fleet_stocktake_refuses_bad_mappings(fleet: Store) -> None:
    with pytest.raises(ValidationError) as caught:
        stocktake.fleet_stocktake(fleet, ["NORTH"])  # type: ignore[arg-type]
    assert caught.value.code == "bad_codes"

    with pytest.raises(ValidationError) as caught:
        stocktake.fleet_stocktake(fleet, {"NORTH": ["GEN-1"], " NORTH ": ["GEN-2"]})
    assert caught.value.code == "duplicate_depot"

    with pytest.raises(NotFoundError) as caught:
        stocktake.fleet_stocktake(fleet, {"WEST": []})
    assert caught.value.code == "depot_not_found"

    with pytest.raises(ValidationError) as caught:
        stocktake.fleet_stocktake(fleet, {"NORTH": ["GEN-1", "GEN-1"]})
    assert caught.value.code == "duplicate_asset"
