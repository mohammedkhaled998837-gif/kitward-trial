"""Depot capacity: limits, headroom, over-capacity, transfer projection."""

from __future__ import annotations

from typing import Any

import pytest

from conftest import at, insert_asset, insert_category, insert_depot, seed_fleet
from kitward import depot_capacity, transfers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def depot(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(entry for entry in report["depots"] if entry["depot_code"] == code)


def category(report: dict[str, Any], depot_code: str, category_code: str) -> dict[str, Any]:
    rows = depot(report, depot_code)["categories"]
    return next(row for row in rows if row["category_code"] == category_code)


def test_current_against_limit_headroom_and_over_capacity(fleet: Store) -> None:
    report = depot_capacity.capacity_report(fleet, {"NORTH": {"POWER": 3}, "SOUTH": {"POWER": 1}})

    assert [entry["depot_code"] for entry in report["depots"]] == ["NORTH", "SOUTH"]
    north = category(report, "NORTH", "POWER")
    assert north == {
        "category_code": "POWER",
        "category_name": "Power tools",
        "limit": 3,
        "current": 2,
        "current_by_status": {"available": 2, "maintenance": 0},
        "transfers_in": 0,
        "transfers_in_codes": [],
        "transfers_out": 0,
        "transfers_out_codes": [],
        "projected": 2,
        "headroom": 1,
        "projected_headroom": 1,
        "over_by": 0,
        "projected_over_by": 0,
        "over_capacity": False,
        "projected_over_capacity": False,
        "utilisation_percent": 66.67,
        "projected_utilisation_percent": 66.67,
    }
    south = category(report, "SOUTH", "POWER")
    assert south["current"] == 2
    assert south["headroom"] == -1
    assert south["over_by"] == 1
    assert south["over_capacity"] is True
    assert south["utilisation_percent"] == 200.0
    assert depot(report, "NORTH")["over_capacity"] is False
    assert depot(report, "SOUTH")["over_capacity"] is True
    assert report["over_capacity"] is True
    assert report["over_capacity_depots"] == ["SOUTH"]
    assert report["projected_over_capacity_depots"] == ["SOUTH"]
    assert report["counted_statuses"] == ["available", "maintenance"]
    assert report["totals"] == {
        "limit": 4,
        "current": 4,
        "limited_current": 4,
        "transfers_in": 0,
        "transfers_out": 0,
        "projected": 4,
        "limited_projected": 4,
        "headroom": 0,
        "projected_headroom": 0,
        "over_capacity_categories": ["POWER"],
        "projected_over_capacity_categories": ["POWER"],
    }


def test_unlimited_categories_report_no_limit_and_never_over(fleet: Store) -> None:
    report = depot_capacity.capacity_report(fleet, {})

    north = category(report, "NORTH", "POWER")
    assert north["limit"] is None
    assert north["current"] == 2
    assert north["headroom"] is None
    assert north["projected_headroom"] is None
    assert north["over_by"] == 0
    assert north["over_capacity"] is False
    assert north["utilisation_percent"] is None
    assert depot(report, "NORTH")["totals"]["limit"] is None
    assert depot(report, "NORTH")["totals"]["headroom"] is None
    assert report["totals"]["limit"] is None
    assert report["totals"]["current"] == 4
    assert report["totals"]["limited_current"] == 0
    assert report["over_capacity"] is False


def test_zero_limit_is_a_real_limit(fleet: Store) -> None:
    insert_category(fleet, "LIFT")
    report = depot_capacity.capacity_report(
        fleet, {"NORTH": {"POWER": 0, "LIFT": 0}, "SOUTH": {"LIFT": 2}}
    )

    power = category(report, "NORTH", "POWER")
    assert power["current"] == 2
    assert power["headroom"] == -2
    assert power["over_by"] == 2
    assert power["over_capacity"] is True
    # No whole to take a percentage of, so no fabricated figure.
    assert power["utilisation_percent"] is None
    # A limited category holding nothing still gets its row.
    lift = category(report, "NORTH", "LIFT")
    assert lift["current"] == 0
    assert lift["headroom"] == 0
    assert lift["over_capacity"] is False
    south_lift = category(report, "SOUTH", "LIFT")
    assert south_lift["current"] == 0
    assert south_lift["headroom"] == 2
    # SOUTH POWER is unlimited and holds assets, so it appears too.
    assert category(report, "SOUTH", "POWER")["limit"] is None


def test_maintenance_counts_retired_and_lost_do_not(fleet: Store) -> None:
    insert_asset(fleet, "PUMP-1", 1, 1, status="maintenance")
    insert_asset(fleet, "OLD-1", 1, 1, status="retired")
    insert_asset(fleet, "GONE-1", 1, 1, status="lost")

    report = depot_capacity.capacity_report(fleet, {"NORTH": {"POWER": 3}})

    north = category(report, "NORTH", "POWER")
    assert north["current"] == 3
    assert north["current_by_status"] == {"available": 2, "maintenance": 1}
    assert north["headroom"] == 0
    assert north["over_capacity"] is False
    assert report["totals"]["current"] == 5


def test_planned_transfer_moves_the_projection_not_the_current(fleet: Store, actor: str) -> None:
    transfers.plan_transfer(fleet, actor, "GEN-1", "SOUTH", at(days=1), at(days=2))

    report = depot_capacity.capacity_report(fleet, {"NORTH": {"POWER": 2}, "SOUTH": {"POWER": 2}})

    north = category(report, "NORTH", "POWER")
    assert north["current"] == 2
    assert north["transfers_out"] == 1
    assert north["transfers_out_codes"] == ["GEN-1"]
    assert north["transfers_in"] == 0
    assert north["projected"] == 1
    assert north["projected_headroom"] == 1
    south = category(report, "SOUTH", "POWER")
    assert south["current"] == 2
    assert south["transfers_in"] == 1
    assert south["transfers_in_codes"] == ["GEN-1"]
    assert south["projected"] == 3
    assert south["over_capacity"] is False
    assert south["projected_over_capacity"] is True
    assert south["projected_over_by"] == 1
    assert report["over_capacity"] is False
    assert report["projected_over_capacity"] is True
    assert report["projected_over_capacity_depots"] == ["SOUTH"]
    # The projection conserves the fleet.
    assert report["totals"]["current"] == report["totals"]["projected"] == 4
    assert report["totals"]["transfers_in"] == report["totals"]["transfers_out"] == 1


def test_in_transit_counts_received_and_cancelled_do_not_double(fleet: Store, actor: str) -> None:
    moving = transfers.plan_transfer(fleet, actor, "GEN-1", "SOUTH", at(days=1), at(days=2))
    transfers.dispatch_transfer(fleet, actor, int(moving["id"]))
    cancelled = transfers.plan_transfer(fleet, actor, "GEN-2", "SOUTH", at(days=1), at(days=2))
    transfers.cancel_transfer(fleet, actor, int(cancelled["id"]))

    report = depot_capacity.capacity_report(fleet, {})
    assert category(report, "NORTH", "POWER")["projected"] == 1
    assert category(report, "NORTH", "POWER")["transfers_out_codes"] == ["GEN-1"]
    assert category(report, "SOUTH", "POWER")["projected"] == 3

    transfers.receive_transfer(fleet, actor, int(moving["id"]))
    report = depot_capacity.capacity_report(fleet, {})
    # Receiving moves the current count; the projection does not move again.
    assert category(report, "NORTH", "POWER")["current"] == 1
    assert category(report, "NORTH", "POWER")["projected"] == 1
    assert category(report, "NORTH", "POWER")["transfers_out"] == 0
    assert category(report, "SOUTH", "POWER")["current"] == 3
    assert category(report, "SOUTH", "POWER")["projected"] == 3
    assert category(report, "SOUTH", "POWER")["transfers_in"] == 0


def test_chained_transfers_land_at_the_final_depot_once(fleet: Store, actor: str) -> None:
    insert_depot(fleet, "EAST")
    transfers.plan_transfer(fleet, actor, "GEN-1", "SOUTH", at(days=1), at(days=2))
    transfers.plan_transfer(fleet, actor, "GEN-1", "EAST", at(days=3), at(days=4))

    report = depot_capacity.capacity_report(fleet, {"EAST": {"POWER": 0}})

    north = category(report, "NORTH", "POWER")
    assert north["transfers_out_codes"] == ["GEN-1"]
    assert north["projected"] == 1
    south = category(report, "SOUTH", "POWER")
    assert south["transfers_in"] == 0
    assert south["transfers_out"] == 0
    assert south["projected"] == 2
    east = category(report, "EAST", "POWER")
    assert east["current"] == 0
    assert east["transfers_in_codes"] == ["GEN-1"]
    assert east["projected"] == 1
    assert east["projected_over_capacity"] is True
    assert report["totals"]["current"] == report["totals"]["projected"] == 4
    assert report["totals"]["transfers_in"] == report["totals"]["transfers_out"] == 1


def test_categories_are_separate_rows_and_totals_keep_limits_apart(
    fleet: Store,
) -> None:
    lift_id = insert_category(fleet, "LIFT")
    insert_asset(fleet, "HOIST-1", 1, lift_id)
    insert_asset(fleet, "HOIST-2", 1, lift_id, status="maintenance")

    report = depot_capacity.capacity_report(fleet, {"NORTH": {"LIFT": 1}})

    rows = depot(report, "NORTH")["categories"]
    assert [row["category_code"] for row in rows] == ["LIFT", "POWER"]
    assert rows[0]["current"] == 2
    assert rows[0]["over_capacity"] is True
    assert rows[1]["limit"] is None
    totals = depot(report, "NORTH")["totals"]
    assert totals["limit"] == 1
    assert totals["current"] == 4
    assert totals["limited_current"] == 2
    assert totals["headroom"] == -1
    assert totals["over_capacity_categories"] == ["LIFT"]


def test_inactive_depot_is_reported_with_its_assets(fleet: Store) -> None:
    west_id = insert_depot(fleet, "WEST", active=0)
    insert_asset(fleet, "GEN-9", west_id, 1)

    report = depot_capacity.capacity_report(fleet, {"WEST": {"POWER": 1}})

    west = depot(report, "WEST")
    assert west["depot_active"] is False
    assert category(report, "WEST", "POWER")["current"] == 1
    assert west["over_capacity"] is False
    assert [entry["depot_code"] for entry in report["depots"]] == ["NORTH", "SOUTH", "WEST"]


def test_depot_with_nothing_appears_with_empty_categories(fleet: Store) -> None:
    insert_depot(fleet, "EAST")
    insert_category(fleet, "LIFT")

    report = depot_capacity.capacity_report(fleet, {})

    east = depot(report, "EAST")
    assert east["categories"] == []
    assert east["totals"]["current"] == 0
    assert east["totals"]["limit"] is None
    # Untouched unlimited categories are omitted, not zero-filled.
    assert [row["category_code"] for row in depot(report, "NORTH")["categories"]] == ["POWER"]


def test_empty_store_reports_no_depots(store: Store) -> None:
    report = depot_capacity.capacity_report(store, {})

    assert report["depots"] == []
    assert report["totals"]["current"] == 0
    assert report["totals"]["projected"] == 0
    assert report["totals"]["limit"] is None
    assert report["over_capacity"] is False
    assert report["projected_over_capacity"] is False


def test_report_is_read_only(fleet: Store, actor: str) -> None:
    transfers.plan_transfer(fleet, actor, "GEN-1", "SOUTH", at(days=1), at(days=2))
    before = fleet.fetch_one("SELECT COUNT(*) AS n FROM audit_log")

    depot_capacity.capacity_report(fleet, {"NORTH": {"POWER": 1}})

    after = fleet.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


def test_validate_limits_normalises_codes(fleet: Store) -> None:
    assert depot_capacity.validate_limits(fleet, {" NORTH ": {" POWER": 5}}) == {
        "NORTH": {"POWER": 5}
    }
    assert depot_capacity.validate_limits(fleet, {"NORTH": {}}) == {"NORTH": {}}
    assert depot_capacity.validate_limits(fleet, {}) == {}


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ([("NORTH", {"POWER": 1})], "bad_limits"),
        ({"NORTH": 3}, "bad_limits"),
        ({"NORTH": {"POWER": -1}}, "bad_int"),
        ({"NORTH": {"POWER": True}}, "bad_int"),
        ({"NORTH": {"POWER": 1.5}}, "bad_int"),
        ({"NORTH": {"POWER": "3"}}, "bad_int"),
        ({"NORTH": {"POWER": 10**12}}, "bad_int"),
        ({"NORTH": {"POWER": 1}, " NORTH": {"POWER": 2}}, "duplicate_depot"),
        ({"NORTH": {"POWER": 1, " POWER": 2}}, "duplicate_category"),
        ({"north depot!": {"POWER": 1}}, "bad_code"),
        ({"NORTH": {"": 1}}, "blank"),
    ],
)
def test_bad_limits_are_refused(fleet: Store, limits: Any, code: str) -> None:
    with pytest.raises(ValidationError) as caught:
        depot_capacity.capacity_report(fleet, limits)
    assert caught.value.code == code
    assert caught.value.exit_status == 2


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        ({"EAST": {"POWER": 1}}, "depot_not_found"),
        ({"NORTH": {"LIFT": 1}}, "category_not_found"),
        ({"EAST": {"LIFT": 1}}, "depot_not_found"),
    ],
)
def test_unknown_depot_or_category_is_not_an_empty_yard(
    fleet: Store, limits: Any, code: str
) -> None:
    with pytest.raises(NotFoundError) as caught:
        depot_capacity.capacity_report(fleet, limits)
    assert caught.value.code == code
    assert caught.value.exit_status == 1


def test_capacity_rows_flatten_the_report(fleet: Store, actor: str) -> None:
    transfers.plan_transfer(fleet, actor, "GEN-1", "SOUTH", at(days=1), at(days=2))
    report = depot_capacity.capacity_report(fleet, {"NORTH": {"POWER": 2}, "SOUTH": {"POWER": 2}})

    assert depot_capacity.capacity_rows(report) == [
        {
            "depot_code": "NORTH",
            "category_code": "POWER",
            "limit": 2,
            "current": 2,
            "transfers_in": 0,
            "transfers_out": 1,
            "projected": 1,
            "headroom": 0,
            "projected_headroom": 1,
            "over_capacity": False,
            "projected_over_capacity": False,
        },
        {
            "depot_code": "SOUTH",
            "category_code": "POWER",
            "limit": 2,
            "current": 2,
            "transfers_in": 1,
            "transfers_out": 0,
            "projected": 3,
            "headroom": 0,
            "projected_headroom": -1,
            "over_capacity": False,
            "projected_over_capacity": True,
        },
    ]


@pytest.mark.parametrize("report", [{}, {"depots": "NORTH"}, {"depots": [{"categories": {}}]}])
def test_capacity_rows_refuses_a_foreign_mapping(report: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        depot_capacity.capacity_rows(report)
    assert caught.value.code == "bad_report"
    assert caught.value.exit_status == 2
