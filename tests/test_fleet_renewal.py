"""Fleet renewal: the schedule partitions the fleet to the cent."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import insert_asset, insert_category, insert_depot, raises_code
from kitward import fleet_renewal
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
) -> None:
    insert_asset(
        store,
        code,
        depot,
        category,
        replacement_cents=replacement,
        status=status,
    )
    store.connection.execute("UPDATE assets SET created_at = ? WHERE code = ?", (created, code))


def _world(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    # Five 365-day years from 2021-01-01 ends 2025-12-31: one day overdue.
    _asset(store, "OLD-1", north, power, created="2021-01-01T00:00:00Z", replacement=1000000)
    _asset(store, "SOON-1", north, tool, created="2021-07-01T00:00:00Z", replacement=500000)
    _asset(store, "MID-1", south, power, created="2023-01-01T00:00:00Z", replacement=800000)
    _asset(store, "NEW-1", south, tool, created="2025-01-01T00:00:00Z", replacement=600000)
    _asset(
        store,
        "RET-1",
        north,
        power,
        created="2020-01-01T00:00:00Z",
        replacement=100000,
        status="retired",
    )
    _asset(store, "FUT-1", south, tool, created="2027-01-01T00:00:00Z", replacement=700000)


def _report(store: Store, **kwargs: object) -> dict:
    return fleet_renewal.renewal_report(
        store,
        as_of=AS_OF,
        life_years=5,
        horizon_years=3,
        **kwargs,  # type: ignore[arg-type]
    )


def test_schedule_partitions_fleet_exactly(store: Store) -> None:
    _world(store)
    audit_before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = _report(store)
    assert store.fetch_one("SELECT COUNT(*) AS n FROM audit_log") == audit_before

    assert [entry["asset_code"] for entry in report["assets"]] == [
        "OLD-1",
        "SOON-1",
        "MID-1",
        "NEW-1",
    ]
    old = report["assets"][0]
    assert old["rank"] == 1
    assert old["renewal_due_at"] == "2025-12-31T00:00:00Z"
    assert old["renewal_year"] == 2025
    assert old["remaining_days"] == -1.0
    assert old["age_days"] == 1826
    assert old["life_consumed_percent"] == 100.05
    assert old["bucket"] == "overdue"
    assert old["reasons"] == ["past_planning_life"]
    assert report["assets"][1]["bucket"] == "year_1"
    assert report["assets"][1]["remaining_days"] == 180.0
    assert report["assets"][2]["bucket"] == "year_2"
    assert report["assets"][2]["remaining_days"] == 729.0
    assert report["assets"][3]["bucket"] == "beyond_horizon"

    schedule = {row["bucket"]: row for row in report["schedule"]}
    assert [row["bucket"] for row in report["schedule"]] == [
        "overdue",
        "year_1",
        "year_2",
        "year_3",
        "beyond_horizon",
    ]
    assert schedule["overdue"]["replacement_cents"] == 1000000
    assert schedule["overdue"]["share_percent"] == 34.48
    assert schedule["year_1"]["cumulative_cents"] == 1500000
    assert schedule["year_1"]["cumulative_share_percent"] == 51.72
    assert schedule["year_2"]["cumulative_cents"] == 2300000
    assert schedule["year_2"]["cumulative_share_percent"] == 79.31
    assert schedule["year_3"]["asset_count"] == 0
    assert schedule["beyond_horizon"]["cumulative_cents"] == 2900000
    assert schedule["beyond_horizon"]["cumulative_share_percent"] == 100.0
    assert sum(row["asset_count"] for row in report["schedule"]) == 4

    totals = report["totals"]
    assert totals["asset_count"] == 4
    assert totals["replacement_cents"] == 2900000
    assert totals["overdue_count"] == 1
    assert totals["due_within_horizon_count"] == 2
    assert totals["due_within_horizon_cents"] == 1300000
    assert totals["beyond_horizon_cents"] == 600000
    assert totals["due_total_cents"] == 2300000
    assert totals["due_share_percent"] == 79.31
    assert totals["annualised_budget_cents"] == 766666.67
    assert totals["peak_bucket"] == "overdue"
    assert totals["peak_cents"] == 1000000
    assert totals["mean_remaining_days"] == 592.0
    assert totals["value_weighted_remaining_days"] == 533.86
    assert totals["excluded_retired_count"] == 1
    assert totals["excluded_retired_cents"] == 100000
    assert totals["excluded_not_in_service"] == 1
    assert report["flags"] == ["overdue_backlog"]


def test_rollups_reconcile_and_zero_fill(store: Store) -> None:
    _world(store)
    report = _report(store)
    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["asset_count"] == 2
    assert depots["NORTH"]["replacement_cents"] == 1500000
    assert depots["NORTH"]["overdue_cents"] == 1000000
    assert depots["NORTH"]["due_within_horizon_cents"] == 500000
    assert depots["SOUTH"]["due_within_horizon_cents"] == 800000
    assert depots["EAST"]["asset_count"] == 0
    assert sum(row["replacement_cents"] for row in report["by_depot"]) == 2900000
    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["replacement_cents"] == 1800000
    assert categories["TOOL"]["replacement_cents"] == 1100000
    assert categories["EMPTY"]["asset_count"] == 0
    assert sum(row["replacement_cents"] for row in report["by_category"]) == 2900000


def test_filters_limit_and_single(store: Store) -> None:
    _world(store)
    north = _report(store, depot_code="NORTH")
    assert north["totals"]["asset_count"] == 2
    assert north["totals"]["replacement_cents"] == 1500000
    limited = _report(store, limit=2)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["OLD-1", "SOON-1"]
    assert limited["totals"]["asset_count"] == 4
    single = fleet_renewal.asset_renewal(store, "MID-1", as_of=AS_OF, life_years=5, horizon_years=3)
    assert single["rank"] == 3
    assert single["bucket"] == "year_2"
    retired = fleet_renewal.asset_renewal(
        store, "RET-1", as_of=AS_OF, life_years=5, horizon_years=3
    )
    assert retired["rank"] is None
    assert retired["bucket"] == "overdue"
    with raises_code(NotFoundError, "asset_not_found"):
        fleet_renewal.asset_renewal(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        fleet_renewal.asset_renewal(store, "FUT-1", as_of=AS_OF)
    with raises_code(NotFoundError, "depot_not_found"):
        _report(store, depot_code="NOPE")
    rows = fleet_renewal.renewal_rows(_report(store))
    assert rows[0]["bucket"] == "overdue"
    assert sum(row["replacement_cents"] for row in rows) == 2900000
    with raises_code(ValidationError, "bad_report"):
        fleet_renewal.renewal_rows({"schedule": "nope"})


def test_past_instant_and_offset_equivalence(store: Store) -> None:
    _world(store)
    past = fleet_renewal.renewal_report(
        store, as_of="2024-01-01T00:00:00Z", life_years=5, horizon_years=3
    )
    # NEW-1 and FUT-1 not yet in service; nothing overdue yet.
    assert past["totals"]["asset_count"] == 3
    assert past["totals"]["overdue_count"] == 0
    assert past["totals"]["excluded_not_in_service"] == 2
    offset = fleet_renewal.renewal_report(
        store, as_of="2026-01-01T02:00:00+02:00", life_years=5, horizon_years=3
    )
    assert offset["totals"] == _report(store)["totals"]


def test_empty_store_and_validation(store: Store) -> None:
    report = fleet_renewal.renewal_report(store, as_of=AS_OF)
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["due_share_percent"] is None
    assert report["totals"]["peak_bucket"] is None
    assert report["totals"]["mean_remaining_days"] is None
    assert report["flags"] == ["no_rentable_fleet"]
    assert len(report["schedule"]) == 7  # overdue + 5 years + beyond

    class OffsetLess(datetime):
        def utcoffset(self) -> timedelta | None:
            return None

    for kwargs, code in [
        ({"life_years": 0}, "bad_int"),
        ({"life_years": 51}, "bad_int"),
        ({"horizon_years": 0}, "bad_int"),
        ({"horizon_years": True}, "bad_int"),
        ({"limit": 0}, "bad_int"),
        ({"limit": 10**5000}, "bad_int"),
        ({"as_of": "2026-01-01T00:00:00.500Z"}, "bad_time"),
        ({"as_of": datetime(2026, 1, 1)}, "bad_time"),
        ({"as_of": OffsetLess(2026, 1, 1, tzinfo=UTC)}, "bad_time"),
    ]:
        with raises_code(ValidationError, code):
            fleet_renewal.renewal_report(store, **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("horizon", [1, 30])
def test_horizon_bounds(store: Store, horizon: int) -> None:
    _world(store)
    report = fleet_renewal.renewal_report(store, as_of=AS_OF, life_years=5, horizon_years=horizon)
    assert len(report["schedule"]) == horizon + 2
    assert sum(row["replacement_cents"] for row in report["schedule"]) == 2900000
