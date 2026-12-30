"""Asset ROI ranking: exact payback, crossing, projection and rank."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_returned_rental,
    raises_code,
)
from kitward import asset_roi_ranking
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2027-01-01T00:00:00Z"


def seed_world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    customer = insert_customer(store, "CUST-1")

    star = insert_asset(store, "STAR-1", north, power, replacement_cents=100_000)
    paid = insert_asset(store, "PAID-1", south, lift, replacement_cents=50_000)
    half = insert_asset(store, "HALF-1", north, lift, replacement_cents=200_000)
    pair = insert_asset(store, "PAIR-1", south, power, replacement_cents=100_000)
    loss = insert_asset(store, "LOSS-1", south, power, replacement_cents=80_000)
    insert_asset(store, "IDLE-1", north, lift, replacement_cents=40_000)
    free = insert_asset(store, "FREE-1", south, power, replacement_cents=0)
    store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES ('FUTURE-1', 'Future', ?, ?, 10000, 50000, 10000, 'available', "
        "'2027-06-01T00:00:00Z')",
        (power, north),
    )

    insert_returned_rental(
        store,
        1,
        customer,
        [star],
        checked_out_at="2026-02-01T00:00:00Z",
        due_at="2026-02-11T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 1, "rental", 90_000, "2026-03-01T00:00:00Z")
    insert_charge(store, 1, "late", 10_000, "2026-04-01T00:00:00Z")
    insert_charge(store, 1, "rental", 999_999, "2027-02-01T00:00:00Z")
    insert_maintenance_order(
        store, star, "2026-05-01T00:00:00Z", "done", 20_000, ends_at="2026-05-02T00:00:00Z"
    )
    insert_maintenance_order(
        store, star, "2026-06-01T00:00:00Z", "scheduled", 999_999, ends_at="2026-06-02T00:00:00Z"
    )
    insert_maintenance_order(
        store, star, "2027-02-01T00:00:00Z", "done", 888_888, ends_at="2027-02-02T00:00:00Z"
    )

    insert_returned_rental(
        store,
        2,
        customer,
        [paid],
        checked_out_at="2026-02-01T00:00:00Z",
        due_at="2026-02-06T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 2, "rental", 60_000, "2026-02-01T00:00:00Z")
    insert_charge(store, 2, "damage", -5_000, "2026-02-06T00:00:00Z")
    insert_charge(store, 2, "cleaning", 999, "2026-02-06T00:00:00Z")
    insert_charge(store, 2, "delivery", 888, "2026-02-06T00:00:00Z")

    insert_returned_rental(
        store,
        3,
        customer,
        [half, pair],
        checked_out_at="2026-03-01T00:00:00Z",
        due_at="2026-03-06T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 3, "rental", 100_001, "2026-03-01T00:00:00Z")

    insert_returned_rental(
        store,
        4,
        customer,
        [loss],
        checked_out_at="2026-03-01T00:00:00Z",
        due_at="2026-03-03T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 4, "rental", 10_000, "2026-03-01T00:00:00Z")
    insert_maintenance_order(
        store, loss, "2026-04-01T00:00:00Z", "done", 30_000, ends_at="2026-04-02T00:00:00Z"
    )

    insert_returned_rental(
        store,
        5,
        customer,
        [free],
        checked_out_at="2026-03-01T00:00:00Z",
        due_at="2026-03-02T00:00:00Z",
        deposit_held_cents=50_000,
    )
    insert_charge(store, 5, "rental", 7_000, "2026-03-01T00:00:00Z")


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def test_ranking_exact_payback_crossing_and_projection(store: Store) -> None:
    seed_world(store)
    report = asset_roi_ranking.roi_ranking(store, as_of=AS_OF)

    assert [asset["asset_code"] for asset in report["assets"]] == [
        "PAID-1",
        "STAR-1",
        "PAIR-1",
        "HALF-1",
        "IDLE-1",
        "LOSS-1",
        "FREE-1",
    ]
    assert [asset["rank"] for asset in report["assets"]] == [1, 2, 3, 4, 5, 6, 7]
    assert report["asset_count"] == 7
    assert report["excluded_not_in_service"] == 1
    assert report["truncated"] is False
    assert report["by_band"] == {
        "paid_back": 1,
        "near_payback": 1,
        "halfway": 1,
        "building": 1,
        "no_return": 1,
        "under_water": 1,
        "no_cost_basis": 1,
    }

    paid = entry(report, "PAID-1")
    assert paid["revenue_cents"] == 55_000
    assert paid["damage_revenue_cents"] == -5_000
    assert paid["net_cents"] == 55_000
    assert paid["payback_percent"] == 110.0
    assert paid["paid_back"] is True
    assert paid["remaining_to_payback_cents"] == 0
    assert paid["first_paid_back_at"] == "2026-02-01T00:00:00Z"
    assert paid["projected_payback_days"] == 0.0
    assert paid["projected_payback_at"] is None
    assert paid["rented_seconds"] == 5 * 86_400
    assert paid["net_per_rented_day_cents"] == 11_000.0

    star = entry(report, "STAR-1")
    assert star["age_days"] == 365
    assert star["revenue_cents"] == 100_000
    assert star["maintenance_cost_cents"] == 20_000
    assert star["maintenance_orders"] == 1
    assert star["net_cents"] == 80_000
    assert star["payback_percent"] == 80.0
    assert star["band"] == "near_payback"
    # Crossed the line in April, later upkeep pulled it back under.
    assert star["first_paid_back_at"] == "2026-04-01T00:00:00Z"
    assert star["paid_back"] is False
    assert star["remaining_to_payback_cents"] == 20_000
    assert star["annualised_net_cents"] == 80_000
    assert star["annualised_roi_percent"] == 80.0
    assert star["projected_payback_days"] == 91.25
    assert star["projected_payback_at"] == "2027-04-02T06:00:00Z"
    assert star["rental_count"] == 1
    assert star["rented_seconds"] == 10 * 86_400
    assert star["net_per_rented_day_cents"] == 8_000.0

    half = entry(report, "HALF-1")
    pair = entry(report, "PAIR-1")
    assert half["revenue_cents"] == 50_001
    assert pair["revenue_cents"] == 50_000
    assert half["payback_percent"] == 25.0
    assert half["band"] == "building"
    assert pair["payback_percent"] == 50.0
    assert pair["band"] == "halfway"

    idle = entry(report, "IDLE-1")
    assert idle["net_cents"] == 0
    assert idle["payback_percent"] == 0.0
    assert idle["projected_payback_days"] is None
    assert idle["net_per_rented_day_cents"] is None

    loss = entry(report, "LOSS-1")
    assert loss["net_cents"] == -20_000
    assert loss["payback_percent"] == -25.0
    assert loss["band"] == "under_water"
    assert loss["remaining_to_payback_cents"] == 100_000
    assert loss["annualised_net_cents"] == -20_000
    assert loss["annualised_roi_percent"] == -25.0
    assert loss["projected_payback_days"] is None
    assert loss["first_paid_back_at"] is None

    free = entry(report, "FREE-1")
    assert free["net_cents"] == 7_000
    assert free["payback_percent"] is None
    assert free["annualised_roi_percent"] is None
    assert free["remaining_to_payback_cents"] == 0
    assert free["first_paid_back_at"] is None

    assert report["totals"] == {
        "replacement_cents": 570_000,
        "revenue_cents": 272_001,
        "maintenance_cost_cents": 50_000,
        "net_cents": 222_001,
        "payback_percent": 38.95,
        "remaining_to_payback_cents": 359_999,
        "paid_back_count": 1,
    }
    assert report["by_depot"] == [
        {
            "depot_code": "NORTH",
            "asset_count": 3,
            "replacement_cents": 340_000,
            "net_cents": 130_001,
            "payback_percent": 38.24,
            "paid_back_count": 0,
        },
        {
            "depot_code": "SOUTH",
            "asset_count": 4,
            "replacement_cents": 230_000,
            "net_cents": 92_000,
            "payback_percent": 40.0,
            "paid_back_count": 1,
        },
    ]
    assert report["by_category"] == [
        {
            "category_code": "LIFT",
            "asset_count": 3,
            "replacement_cents": 290_000,
            "net_cents": 105_001,
            "payback_percent": 36.21,
            "paid_back_count": 1,
        },
        {
            "category_code": "POWER",
            "asset_count": 4,
            "replacement_cents": 280_000,
            "net_cents": 117_000,
            "payback_percent": 41.79,
            "paid_back_count": 0,
        },
    ]


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_world(store)
    north = asset_roi_ranking.roi_ranking(store, as_of=AS_OF, depot_code="NORTH")
    assert [asset["asset_code"] for asset in north["assets"]] == [
        "STAR-1",
        "HALF-1",
        "IDLE-1",
    ]
    assert [asset["rank"] for asset in north["assets"]] == [1, 2, 3]
    assert north["totals"]["net_cents"] == 130_001

    lift = asset_roi_ranking.roi_ranking(store, as_of=AS_OF, category_code="LIFT", limit=2)
    assert [asset["asset_code"] for asset in lift["assets"]] == ["PAID-1", "HALF-1"]
    assert lift["asset_count"] == 3
    assert lift["truncated"] is True
    assert lift["totals"]["net_cents"] == 105_001

    single = asset_roi_ranking.ranked_asset_roi(store, "STAR-1", as_of=AS_OF)
    assert single["rank"] == 2
    assert single["as_of"] == AS_OF
    assert single["net_cents"] == 80_000

    rows = asset_roi_ranking.roi_rows(asset_roi_ranking.roi_ranking(store, as_of=AS_OF))
    assert rows[0] == {
        "rank": 1,
        "asset_code": "PAID-1",
        "depot_code": "SOUTH",
        "category_code": "LIFT",
        "status": "available",
        "replacement_cents": 50_000,
        "revenue_cents": 55_000,
        "maintenance_cost_cents": 0,
        "net_cents": 55_000,
        "payback_percent": 110.0,
        "band": "paid_back",
        "remaining_to_payback_cents": 0,
        "annualised_roi_percent": 110.0,
        "projected_payback_days": 0.0,
    }
    assert len(rows) == 7


def test_ties_break_on_net_then_code(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    for rental_id, (code, replacement, revenue) in enumerate(
        [("A-1", 100_000, 50_000), ("B-1", 200_000, 100_000), ("C-1", 100_000, 50_000)],
        start=1,
    ):
        asset = insert_asset(store, code, depot, category, replacement_cents=replacement)
        insert_returned_rental(
            store,
            rental_id,
            customer,
            [asset],
            checked_out_at="2026-02-01T00:00:00Z",
            due_at="2026-02-02T00:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, rental_id, "rental", revenue, "2026-02-01T00:00:00Z")

    report = asset_roi_ranking.roi_ranking(store, as_of=AS_OF)
    assert [asset["asset_code"] for asset in report["assets"]] == ["B-1", "A-1", "C-1"]
    assert all(asset["payback_percent"] == 50.0 for asset in report["assets"])


def test_band_uses_exact_fraction_not_display(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset = insert_asset(store, "EDGE-1", depot, category, replacement_cents=250_000)
    insert_returned_rental(
        store,
        1,
        customer,
        [asset],
        checked_out_at="2026-02-01T00:00:00Z",
        due_at="2026-02-02T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 1, "rental", 187_490, "2026-02-01T00:00:00Z")

    edge = entry(asset_roi_ranking.roi_ranking(store, as_of=AS_OF), "EDGE-1")
    assert edge["payback_percent"] == 75.0
    assert edge["band"] == "halfway"


def test_offset_as_of_and_read_only(store: Store) -> None:
    seed_world(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = asset_roi_ranking.roi_ranking(store, as_of="2027-01-01T02:00:00+02:00")
    assert report["as_of"] == AS_OF
    assert report["totals"]["net_cents"] == 222_001
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


def test_empty_store(store: Store) -> None:
    report = asset_roi_ranking.roi_ranking(store, as_of=AS_OF)
    assert report["assets"] == []
    assert report["asset_count"] == 0
    assert report["totals"]["payback_percent"] is None
    assert report["totals"]["net_cents"] == 0
    assert asset_roi_ranking.roi_rows(report) == []


def test_refusals(store: Store) -> None:
    seed_world(store)
    with raises_code(ValidationError, "bad_time"):
        asset_roi_ranking.roi_ranking(store, as_of="2027-01-01T00:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        asset_roi_ranking.roi_ranking(store, as_of=datetime(2027, 1, 1))
    with raises_code(ValidationError, "bad_time"):
        asset_roi_ranking.roi_ranking(
            store, as_of=datetime(2027, 1, 1, tzinfo=UTC).replace(microsecond=1)
        )
    with raises_code(NotFoundError, "depot_not_found"):
        asset_roi_ranking.roi_ranking(store, as_of=AS_OF, depot_code="EAST")
    with raises_code(NotFoundError, "category_not_found"):
        asset_roi_ranking.roi_ranking(store, as_of=AS_OF, category_code="AIR")
    for bad_limit in (0, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            asset_roi_ranking.roi_ranking(store, as_of=AS_OF, limit=bad_limit)  # type: ignore[arg-type]
    with raises_code(NotFoundError, "asset_not_found"):
        asset_roi_ranking.ranked_asset_roi(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_roi_ranking.ranked_asset_roi(store, "FUTURE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_report"):
        asset_roi_ranking.roi_rows({"assets": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_report"):
        asset_roi_ranking.roi_rows({})
