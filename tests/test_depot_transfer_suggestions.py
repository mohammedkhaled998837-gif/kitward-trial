"""Depot rebalance suggestions: demand-weighted targets, exact moves."""

from __future__ import annotations

from datetime import timedelta

from conftest import (
    START,
    at,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_reservation,
    insert_transfer,
    raises_code,
    stamp,
)
from kitward import depot_transfer_suggestions as suggestions
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store


def _world(store: Store) -> dict[str, int]:
    """NORTH one booked generator, SOUTH three with one booked a day.

    Demand over the horizon is six asset-days at NORTH against one at
    SOUTH, so the four-asset fleet targets three at NORTH, one at
    SOUTH.
    """
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    ids = {
        "north": north,
        "south": south,
        "power": power,
        "customer": customer,
        "N1": insert_asset(store, "N1", north, power),
        "S1": insert_asset(store, "S1", south, power),
        "S2": insert_asset(store, "S2", south, power),
        "S3": insert_asset(store, "S3", south, power),
    }
    insert_reservation(
        store,
        customer,
        [(ids["N1"], 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=6)),
        quoted_cents=60000,
    )
    insert_reservation(
        store,
        customer,
        [(ids["S1"], 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=1)),
        quoted_cents=10000,
    )
    # Draft and cancelled demand never held an asset.
    insert_reservation(
        store,
        customer,
        [(ids["S2"], 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=10)),
        status="draft",
        quoted_cents=100000,
    )
    insert_reservation(
        store,
        customer,
        [(ids["S3"], 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=10)),
        status="cancelled",
        quoted_cents=100000,
    )
    return ids


def _row(report: dict, depot: str, category: str = "POWER") -> dict:
    for entry in report["depots"]:
        if entry["depot_code"] == depot:
            for row in entry["categories"]:
                if row["category_code"] == category:
                    return row
    raise AssertionError(f"no row for {depot}/{category}")


def test_demand_weighted_rebalance_exact(store: Store) -> None:
    _world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after  # read-only

    assert report["as_of"] == "2026-02-02T09:00:00Z"
    assert report["horizon_end"] == "2026-02-16T09:00:00Z"
    north = _row(report, "NORTH")
    assert north["supply"] == 1
    assert north["demand_asset_days"] == 6.0
    assert north["demand_share_percent"] == 85.71
    assert north["peak_demand"] == 1
    assert north["target"] == 3
    assert north["need"] == 2
    assert north["surplus"] == 0
    assert north["suggested_in"] == 2
    assert north["projected_after"] == 3
    assert north["remaining_need"] == 0

    south = _row(report, "SOUTH")
    assert south["supply"] == 3
    assert south["demand_asset_days"] == 1.0
    assert south["demand_share_percent"] == 14.29
    assert south["target"] == 1
    assert south["surplus"] == 2
    # S1 is booked inside the horizon; only the free pair can move.
    assert south["movable_codes"] == ["S2", "S3"]
    assert south["suggested_out"] == 2
    assert south["projected_after"] == 1

    assert report["suggestions"] == [
        {
            "category_code": "POWER",
            "from_depot": "SOUTH",
            "to_depot": "NORTH",
            "asset_codes": ["S2", "S3"],
            "count": 2,
            "reason": "demand_rebalance",
            "donor_supply": 3,
            "donor_surplus": 2,
            "recipient_supply": 1,
            "recipient_target": 3,
            "recipient_need": 2,
            "recipient_peak_demand": 1,
        }
    ]
    assert report["totals"] == {
        "suggestion_count": 1,
        "assets_to_move": 2,
        "total_need": 2,
        "total_surplus": 2,
        "remaining_need": 0,
        "remaining_surplus": 0,
    }
    assert suggestions.suggestion_rows(report) == [
        {
            "category_code": "POWER",
            "from_depot": "SOUTH",
            "to_depot": "NORTH",
            "asset_codes": "S2,S3",
            "count": 2,
            "reason": "demand_rebalance",
        }
    ]


def test_capacity_limit_caps_target_and_redistributes(store: Store) -> None:
    _world(store)
    report = suggestions.transfer_suggestions(
        store, as_of=START, within_days=14, limits={"NORTH": {"POWER": 2}}
    )
    north = _row(report, "NORTH")
    south = _row(report, "SOUTH")
    assert (north["limit"], north["target"], north["need"]) == (2, 2, 1)
    assert (south["target"], south["surplus"]) == (2, 1)
    assert [item["asset_codes"] for item in report["suggestions"]] == [["S2"]]
    assert report["totals"]["assets_to_move"] == 1


def test_unmovable_surplus_stays_visible(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    n1 = insert_asset(store, "N1", north, power)
    s1 = insert_asset(store, "S1", south, power)
    insert_asset(store, "S2", south, power, status="maintenance")
    s3 = insert_asset(store, "S3", south, power)
    insert_asset(store, "S4", south, power)
    insert_maintenance(store, s3, at(days=2), at(days=3), "scheduled")
    insert_reservation(
        store,
        customer,
        [(n1, 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=6)),
        quoted_cents=60000,
    )
    insert_reservation(
        store,
        customer,
        [(s1, 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=1)),
        quoted_cents=10000,
    )
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    # Five assets split 6:1 by demand: 30/7 and 5/7, largest
    # remainder to SOUTH, so targets are four and one.
    assert _row(report, "NORTH")["target"] == 4
    south_row = _row(report, "SOUTH")
    assert south_row["supply"] == 4
    assert south_row["surplus"] == 3
    assert south_row["movable_codes"] == ["S4"]
    assert [item["asset_codes"] for item in report["suggestions"]] == [["S4"]]
    assert report["totals"]["remaining_need"] == 2
    assert report["totals"]["remaining_surplus"] == 2


def test_live_transfer_projects_supply_and_blocks_offer(store: Store) -> None:
    ids = _world(store)
    # S2 is already planned to NORTH: projected supply already
    # reflects it, and it is not offered again.
    insert_transfer(
        store,
        ids["S2"],
        at(days=1),
        at(days=2),
        "planned",
        from_depot_id=ids["south"],
        to_depot_id=ids["north"],
    )
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    assert _row(report, "NORTH")["supply"] == 2
    assert _row(report, "NORTH")["need"] == 1
    south = _row(report, "SOUTH")
    assert south["supply"] == 2
    assert south["movable_codes"] == ["S3"]
    assert [item["asset_codes"] for item in report["suggestions"]] == [["S3"]]


def test_peak_demand_and_horizon_clipping(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    n1 = insert_asset(store, "N1", north, power)
    n2 = insert_asset(store, "N2", north, power)
    insert_asset(store, "S1", south, power)
    # Overlapping pair at NORTH, one running past the horizon end;
    # a third line touching the horizon start from before counts
    # only inside it.
    insert_reservation(
        store,
        customer,
        [(n1, 10000)],
        starts_at=stamp(at(days=-2)),
        ends_at=stamp(at(days=2)),
        quoted_cents=40000,
    )
    insert_reservation(
        store,
        customer,
        [(n2, 10000)],
        starts_at=stamp(at(days=1)),
        ends_at=stamp(at(days=30)),
        quoted_cents=290000,
    )
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=7)
    north_row = _row(report, "NORTH")
    assert north_row["demand_lines"] == 2
    assert north_row["demand_asset_days"] == 8.0  # 2 clipped + 6 clipped
    assert north_row["peak_demand"] == 2
    # All demand at NORTH: the whole three-asset fleet targets there.
    assert north_row["target"] == 3
    assert [item["asset_codes"] for item in report["suggestions"]] == [["S1"]]


def test_no_demand_no_moves_without_limits(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    insert_asset(store, "N1", north, power)
    insert_asset(store, "N2", north, power)
    insert_asset(store, "S1", south, power)
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    assert report["suggestions"] == []
    assert _row(report, "NORTH")["target"] == 2
    assert _row(report, "NORTH")["demand_share_percent"] is None
    assert report["totals"]["assets_to_move"] == 0


def test_over_capacity_relief_without_demand(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    insert_asset(store, "N1", north, power)
    insert_asset(store, "N2", north, power)
    insert_asset(store, "S1", south, power)
    report = suggestions.transfer_suggestions(
        store,
        as_of=START,
        within_days=14,
        limits={"NORTH": {"POWER": 1}, "SOUTH": {"POWER": 5}},
    )
    north_row = _row(report, "NORTH")
    assert (north_row["target"], north_row["over_limit_by"]) == (1, 1)
    assert _row(report, "SOUTH")["headroom"] == 4
    assert len(report["suggestions"]) == 1
    item = report["suggestions"][0]
    assert item["reason"] == "over_capacity_relief"
    assert (item["from_depot"], item["to_depot"], item["asset_codes"]) == (
        "NORTH",
        "SOUTH",
        ["N1"],
    )
    assert _row(report, "NORTH")["projected_after"] == 1


def test_inactive_depot_is_surplus_never_recipient(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    east = insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    n1 = insert_asset(store, "N1", north, power)
    insert_asset(store, "E1", east, power)
    insert_reservation(
        store,
        customer,
        [(n1, 10000)],
        starts_at=stamp(START),
        ends_at=stamp(at(days=3)),
        quoted_cents=30000,
    )
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    east_row = _row(report, "EAST")
    assert east_row["depot_active"] is False
    assert (east_row["target"], east_row["surplus"]) == (0, 1)
    assert [item["asset_codes"] for item in report["suggestions"]] == [["E1"]]
    assert report["suggestions"][0]["to_depot"] == "NORTH"


def test_offset_text_as_of_matches_utc(store: Store) -> None:
    _world(store)
    by_text = suggestions.transfer_suggestions(
        store, as_of="2026-02-02T11:00:00+02:00", within_days=14
    )
    by_moment = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    assert by_text == by_moment


def test_validation_matrix(store: Store) -> None:
    _world(store)
    for bad_days in (0, 366, True, 1.5, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            suggestions.transfer_suggestions(store, as_of=START, within_days=bad_days)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_time"):
        suggestions.transfer_suggestions(
            store, as_of=START + timedelta(microseconds=1), within_days=14
        )
    with raises_code(ValidationError, "bad_time"):
        suggestions.transfer_suggestions(store, as_of=START.replace(tzinfo=None), within_days=14)
    with raises_code(ValidationError, "bad_limits"):
        suggestions.transfer_suggestions(
            store, as_of=START, within_days=14, limits={"NORTH": {"POWER": 10**5000}}
        )
    with raises_code(NotFoundError, "depot_not_found"):
        suggestions.transfer_suggestions(
            store, as_of=START, within_days=14, limits={"WEST": {"POWER": 1}}
        )
    with raises_code(ValidationError, "bad_report"):
        suggestions.suggestion_rows({"suggestions": "nope"})
    with raises_code(ValidationError, "bad_report"):
        suggestions.suggestion_rows({})


def test_empty_store(store: Store) -> None:
    report = suggestions.transfer_suggestions(store, as_of=START, within_days=14)
    assert report["depots"] == []
    assert report["suggestions"] == []
    assert report["totals"]["assets_to_move"] == 0
    assert suggestions.suggestion_rows(report) == []
