"""Asset lifecycle cost: capital consumed plus upkeep against earnings."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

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
from kitward import asset_lifecycle_cost
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2026-01-01T00:00:00Z"


def _asset(
    store: Store,
    code: str,
    depot: int,
    category: int,
    *,
    created: str,
    replacement: int,
    status: str = "available",
) -> int:
    asset_id = insert_asset(
        store, code, depot, category, replacement_cents=replacement, status=status
    )
    store.connection.execute("UPDATE assets SET created_at = ? WHERE code = ?", (created, code))
    return asset_id


def _world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "ACME")
    # Five 365-day years from 2021-01-01 ends 2025-12-31: past life.
    old = _asset(store, "OLD-1", north, power, created="2021-01-01T00:00:00Z", replacement=1000000)
    gen = _asset(store, "GEN-1", north, power, created="2025-01-01T00:00:00Z", replacement=500000)
    saw = _asset(store, "SAW-1", south, tool, created="2025-07-02T00:00:00Z", replacement=200000)
    _asset(store, "NEW-1", south, tool, created=AS_OF, replacement=300000)
    _asset(
        store,
        "RET-1",
        north,
        power,
        created="2025-01-01T00:00:00Z",
        replacement=100000,
        status="retired",
    )
    _asset(store, "FUT-1", south, tool, created="2027-01-01T00:00:00Z", replacement=700000)

    insert_maintenance_order(
        store, old, "2025-06-01T00:00:00Z", "done", 50000, ends_at="2025-06-02T00:00:00Z"
    )
    insert_maintenance_order(
        store, old, "2026-02-01T00:00:00Z", "scheduled", 7000, ends_at="2026-02-02T00:00:00Z"
    )
    insert_maintenance_order(
        store, gen, "2025-06-01T00:00:00Z", "done", 10000, ends_at="2025-06-02T00:00:00Z"
    )
    # Cross-depot hire: 30,001 split NORTH first, remainder to OLD-1.
    insert_returned_rental(
        store,
        1,
        customer,
        [old, saw],
        checked_out_at="2025-03-01T00:00:00Z",
        due_at="2025-03-03T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 1, "rental", 30001, "2025-03-03T00:00:00Z")
    insert_returned_rental(
        store,
        2,
        customer,
        [gen],
        checked_out_at="2025-04-01T00:00:00Z",
        due_at="2025-04-11T00:00:00Z",
        deposit_held_cents=50000,
    )
    insert_charge(store, 2, "rental", 120000, "2025-04-11T00:00:00Z")
    # Line-less rental: its charge is unattributed, never guessed.
    insert_returned_rental(
        store,
        3,
        customer,
        [],
        checked_out_at="2025-05-01T00:00:00Z",
        due_at="2025-05-02T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, 3, "other", 777, "2025-05-02T00:00:00Z")


def _report(store: Store, **kwargs: object) -> dict:
    options: dict[str, object] = {"as_of": AS_OF, "life_years": 5, "salvage_percent": 10}
    options.update(kwargs)
    return asset_lifecycle_cost.lifecycle_cost_report(store, **options)  # type: ignore[arg-type]


def test_lifecycle_cost_exact(store: Store) -> None:
    _world(store)
    audit_before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = _report(store)
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == audit_before

    assert [entry["asset_code"] for entry in report["assets"]] == [
        "OLD-1",
        "RET-1",
        "SAW-1",
        "NEW-1",
        "GEN-1",
    ]
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    old = by_code["OLD-1"]
    assert old["rank"] == 1
    assert old["age_days"] == 1826.0
    assert old["life_consumed_percent"] == 100.0
    assert old["salvage_cents"] == 100000
    assert old["accumulated_depreciation_cents"] == 900000
    assert old["book_value_cents"] == 100000
    assert old["maintenance_cents"] == 50000
    assert old["committed_maintenance_cents"] == 7000
    assert old["lifecycle_cost_cents"] == 950000
    assert old["revenue_cents"] == 15001
    assert old["net_position_cents"] == -934999
    assert old["cost_recovery_percent"] == 1.58
    assert old["band"] == "deep"
    assert old["booked_days"] == 2.0
    assert old["cost_per_booked_day_cents"] == 475000.0
    assert old["revenue_per_booked_day_cents"] == 7500.5
    assert old["projected_maintenance_cents"] == 0
    assert old["projected_total_lifecycle_cents"] == 950000
    assert old["projected_net_position_cents"] == -934999
    assert "past_planning_life" in old["reasons"]
    assert "fully_depreciated" in old["reasons"]

    gen = by_code["GEN-1"]
    assert gen["age_days"] == 365.0
    assert gen["accumulated_depreciation_cents"] == 90000
    assert gen["book_value_cents"] == 410000
    assert gen["lifecycle_cost_cents"] == 100000
    assert gen["revenue_cents"] == 120000
    assert gen["net_position_cents"] == 20000
    assert gen["cost_recovery_percent"] == 120.0
    assert gen["band"] == "recovered"
    assert gen["cost_per_booked_day_cents"] == 10000.0
    assert gen["revenue_per_booked_day_cents"] == 12000.0
    assert gen["annualised_cost_cents"] == 100000
    assert gen["remaining_life_days"] == 1460.0
    assert gen["projected_maintenance_cents"] == 40000
    assert gen["projected_total_lifecycle_cents"] == 500000
    assert gen["projected_net_position_cents"] == 100000

    saw = by_code["SAW-1"]
    assert saw["age_days"] == 183.0
    assert saw["accumulated_depreciation_cents"] == 18049
    assert saw["lifecycle_cost_cents"] == 18049
    assert saw["revenue_cents"] == 15000
    assert saw["net_position_cents"] == -3049
    assert saw["cost_recovery_percent"] == 83.11
    assert saw["band"] == "near"
    assert saw["annualised_cost_cents"] == 35999
    assert saw["projected_total_lifecycle_cents"] == 180000
    assert saw["projected_net_position_cents"] == -30410

    new = by_code["NEW-1"]
    assert new["band"] == "no_cost"
    assert new["cost_recovery_percent"] is None
    assert new["projected_total_lifecycle_cents"] is None
    assert new["reasons"] == ["never_hired"]
    retired = by_code["RET-1"]
    assert retired["band"] == "no_revenue"
    assert retired["lifecycle_cost_cents"] == 18000

    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["replacement_cents"] == 2100000
    assert totals["salvage_cents"] == 210000
    assert totals["accumulated_depreciation_cents"] == 1026049
    assert totals["book_value_cents"] == 1073951
    assert totals["maintenance_cents"] == 60000
    assert totals["committed_maintenance_cents"] == 7000
    assert totals["lifecycle_cost_cents"] == 1086049
    assert totals["revenue_cents"] == 150001
    assert totals["unattributed_revenue_cents"] == 777
    assert totals["total_charges_cents"] == 150778
    assert totals["revenue_cents"] + totals["unattributed_revenue_cents"] == 150778
    assert totals["net_position_cents"] == -936048
    assert totals["cost_recovery_percent"] == 13.81
    assert totals["excluded_not_in_service_count"] == 1
    assert totals["excluded_not_in_service_cents"] == 700000
    assert report["by_band"] == {
        "recovered": 1,
        "near": 1,
        "behind": 0,
        "deep": 1,
        "no_revenue": 1,
        "no_cost": 1,
    }

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["EAST"]["asset_count"] == 0
    assert depots["NORTH"]["lifecycle_cost_cents"] == 950000 + 100000 + 18000
    assert depots["SOUTH"]["revenue_cents"] == 15000
    assert sum(row["lifecycle_cost_cents"] for row in report["by_depot"]) == 1086049
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["EMPTY"]["asset_count"] == 0
    assert sum(row["revenue_cents"] for row in report["by_category"]) == 150001


def test_filters_limit_single_and_rows(store: Store) -> None:
    _world(store)
    north = _report(store, depot_code="NORTH")
    assert [entry["asset_code"] for entry in north["assets"]] == ["OLD-1", "RET-1", "GEN-1"]
    assert north["totals"]["lifecycle_cost_cents"] == 1068000
    limited = _report(store, limit=2)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["OLD-1", "RET-1"]
    assert limited["totals"]["asset_count"] == 5

    single = asset_lifecycle_cost.asset_lifecycle_cost(
        store, "GEN-1", as_of=AS_OF, life_years=5, salvage_percent=10
    )
    assert single["rank"] == 5
    assert single["net_position_cents"] == 20000
    rows = asset_lifecycle_cost.lifecycle_cost_rows(_report(store))
    assert rows[0]["asset_code"] == "OLD-1"
    assert sum(row["lifecycle_cost_cents"] for row in rows) == 1086049
    with raises_code(ValidationError, "bad_report"):
        asset_lifecycle_cost.lifecycle_cost_rows({"assets": "nope"})
    with raises_code(NotFoundError, "asset_not_found"):
        asset_lifecycle_cost.asset_lifecycle_cost(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle_cost.asset_lifecycle_cost(store, "FUT-1", as_of=AS_OF)


def test_past_instant_and_offset_equivalence(store: Store) -> None:
    _world(store)
    past = asset_lifecycle_cost.lifecycle_cost_report(
        store, as_of="2025-01-01T00:00:00Z", life_years=5, salvage_percent=10
    )
    codes = {entry["asset_code"] for entry in past["assets"]}
    assert codes == {"OLD-1", "GEN-1", "RET-1"}
    assert past["totals"]["revenue_cents"] == 0
    offset = asset_lifecycle_cost.lifecycle_cost_report(
        store, as_of="2026-01-01T02:00:00+02:00", life_years=5, salvage_percent=10
    )
    assert offset == _report(store)


def test_empty_store(store: Store) -> None:
    report = _report(store)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["cost_recovery_percent"] is None


def test_validation(store: Store) -> None:
    _world(store)
    with raises_code(ValidationError, "bad_int"):
        _report(store, life_years=0)
    with raises_code(ValidationError, "bad_int"):
        _report(store, salvage_percent=91)
    with raises_code(ValidationError, "bad_int"):
        _report(store, limit=10**5000)
    with raises_code(ValidationError, "bad_int"):
        _report(store, limit=True)
    with raises_code(NotFoundError, "depot_not_found"):
        _report(store, depot_code="NOWHERE")
    with raises_code(NotFoundError, "category_not_found"):
        _report(store, category_code="NOWHERE")
    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle_cost.lifecycle_cost_report(store, as_of="2026-01-01T00:00:00.5Z")
    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle_cost.lifecycle_cost_report(
            store,
            as_of=datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))).replace(tzinfo=None),
        )

    class OffsetLess(datetime):
        def utcoffset(self):  # type: ignore[override]
            return None

    with raises_code(ValidationError, "bad_time"):
        asset_lifecycle_cost.lifecycle_cost_report(store, as_of=OffsetLess(2026, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize("salvage", [0, 90])
def test_salvage_bounds(store: Store, salvage: int) -> None:
    _world(store)
    report = asset_lifecycle_cost.lifecycle_cost_report(
        store, as_of=AS_OF, life_years=5, salvage_percent=salvage
    )
    old = next(entry for entry in report["assets"] if entry["asset_code"] == "OLD-1")
    assert old["book_value_cents"] == old["salvage_cents"]
