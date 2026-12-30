"""Fleet age profile, exact from in-service instants."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from conftest import audit_count, insert_asset, insert_category, insert_depot, raises_code
from kitward.asset_age_profile import age_profile, age_rows, asset_age
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T09:00:00Z"


def _asset(
    store: Store,
    code: str,
    depot_id: int,
    category_id: int,
    in_service_at: str,
    *,
    replacement_cents: int,
    status: str = "available",
    meter_hours: int = 0,
) -> None:
    asset_id = insert_asset(
        store,
        code,
        depot_id,
        category_id,
        replacement_cents=replacement_cents,
        status=status,
        meter_hours=meter_hours,
    )
    store.connection.execute(
        "UPDATE assets SET created_at = ? WHERE id = ?", (in_service_at, asset_id)
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST", active=0)
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    _asset(
        store,
        "OLD-1",
        north,
        power,
        "2016-07-01T09:00:00Z",
        replacement_cents=1_000_000,
        meter_hours=5000,
    )
    _asset(
        store,
        "MID-1",
        north,
        lift,
        "2021-07-01T09:00:00Z",
        replacement_cents=500_000,
        status="maintenance",
    )
    _asset(store, "NEW-1", south, power, "2025-07-01T09:00:00Z", replacement_cents=2_000_000)
    _asset(store, "BABY-1", south, lift, "2026-06-01T09:00:00Z", replacement_cents=100_000)
    _asset(
        store,
        "RET-1",
        south,
        power,
        "2019-07-01T09:00:00Z",
        replacement_cents=300_000,
        status="retired",
    )
    _asset(store, "FUTURE-1", north, power, "2027-01-01T09:00:00Z", replacement_cents=700_000)


def test_profile_exact_ages_bands_and_totals(store: Store) -> None:
    _seed(store)
    report = age_profile(store, as_of=AS_OF)
    assert report["as_of"] == AS_OF
    assert report["life_years"] == 10
    assert [entry["asset_code"] for entry in report["assets"]] == [
        "OLD-1",
        "RET-1",
        "MID-1",
        "NEW-1",
        "BABY-1",
    ]
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    # Leap days 2020 and 2024 make ten calendar years 3,652 days.
    assert by_code["OLD-1"]["age_seconds"] == 3652 * 86_400
    assert by_code["OLD-1"]["age_days"] == 3652.0
    assert by_code["OLD-1"]["age_years"] == 10.01
    assert by_code["OLD-1"]["band"] == "over_10y"
    assert by_code["OLD-1"]["past_life"] is True
    assert by_code["OLD-1"]["remaining_life_percent"] == -0.05
    assert by_code["RET-1"]["age_days"] == 2557.0
    assert by_code["MID-1"]["age_days"] == 1826.0
    assert by_code["MID-1"]["band"] == "5_to_10y"
    assert by_code["MID-1"]["remaining_life_percent"] == 49.97
    # Exactly 365 days old is the lower edge of 1_to_3y, not under_1y.
    assert by_code["NEW-1"]["age_days"] == 365.0
    assert by_code["NEW-1"]["band"] == "1_to_3y"
    assert by_code["NEW-1"]["remaining_life_percent"] == 90.0
    assert by_code["BABY-1"]["age_days"] == 30.0
    assert by_code["BABY-1"]["band"] == "under_1y"

    totals = report["totals"]
    assert totals["asset_count"] == 5
    assert totals["working_count"] == 4
    assert totals["retired_count"] == 1
    assert totals["lost_count"] == 0
    assert totals["excluded_not_in_service"] == 1
    assert totals["replacement_cents"] == 3_900_000
    assert totals["mean_age_days"] == 1686.0
    assert totals["mean_age_years"] == 4.62
    assert totals["median_age_days"] == 1826.0
    assert totals["min_age_days"] == 30.0
    assert totals["max_age_days"] == 3652.0
    # Weighted by replacement cost: the young expensive NEW-1 pulls
    # the mean below the plain average despite OLD-1.
    assert totals["value_weighted_mean_age_days"] == 1555.15
    assert totals["past_life_count"] == 1
    assert totals["past_life_replacement_cents"] == 1_000_000
    assert totals["past_life_share_percent"] == 20.0
    assert totals["past_life_replacement_share_percent"] == 25.64
    assert totals["oldest_asset_code"] == "OLD-1"
    assert totals["newest_asset_code"] == "BABY-1"
    assert report["assets_truncated"] is False


def test_bands_and_rollups_reconcile(store: Store) -> None:
    _seed(store)
    report = age_profile(store, as_of=AS_OF)
    bands = {band["band"]: band for band in report["bands"]}
    assert [band["band"] for band in report["bands"]] == [
        "under_1y",
        "1_to_3y",
        "3_to_5y",
        "5_to_10y",
        "over_10y",
    ]
    assert bands["under_1y"]["asset_count"] == 1
    assert bands["under_1y"]["replacement_share_percent"] == 2.56
    assert bands["1_to_3y"]["replacement_cents"] == 2_000_000
    assert bands["1_to_3y"]["replacement_share_percent"] == 51.28
    assert bands["3_to_5y"]["asset_count"] == 0
    assert bands["3_to_5y"]["mean_age_days"] is None
    assert bands["3_to_5y"]["share_percent"] == 0.0
    assert bands["5_to_10y"]["asset_count"] == 2
    assert bands["5_to_10y"]["share_percent"] == 40.0
    assert bands["5_to_10y"]["replacement_share_percent"] == 20.51
    assert bands["over_10y"]["past_life_count"] == 1
    for view in ("bands", "by_depot", "by_category", "by_status", "cohorts"):
        assert sum(row["asset_count"] for row in report[view]) == 5
        assert sum(row["replacement_cents"] for row in report[view]) == 3_900_000

    depots = {row["depot_code"]: row for row in report["by_depot"]}
    assert depots["NORTH"]["asset_count"] == 2
    assert depots["NORTH"]["mean_age_days"] == 2739.0
    assert depots["SOUTH"]["asset_count"] == 3
    assert depots["SOUTH"]["mean_age_days"] == 984.0
    assert depots["EAST"]["asset_count"] == 0
    assert depots["EAST"]["active"] is False
    assert depots["EAST"]["value_weighted_mean_age_days"] is None

    categories = {row["category_code"]: row for row in report["by_category"]}
    assert categories["POWER"]["asset_count"] == 3
    assert categories["POWER"]["mean_age_days"] == 2191.33
    assert categories["LIFT"]["asset_count"] == 2
    assert categories["LIFT"]["mean_age_days"] == 928.0

    statuses = {row["status"]: row for row in report["by_status"]}
    assert statuses["available"]["asset_count"] == 3
    assert statuses["maintenance"]["asset_count"] == 1
    assert statuses["retired"]["asset_count"] == 1
    assert statuses["lost"]["asset_count"] == 0

    assert [row["in_service_year"] for row in report["cohorts"]] == [
        2016,
        2019,
        2021,
        2025,
        2026,
    ]
    assert report["cohorts"][0]["mean_age_days"] == 3652.0


def test_life_years_moves_past_life(store: Store) -> None:
    _seed(store)
    report = age_profile(store, as_of=AS_OF, life_years=5)
    # MID-1 at 1,826 days is one day past a five 365-day-year life.
    assert report["totals"]["past_life_count"] == 3
    assert report["totals"]["past_life_replacement_cents"] == 1_800_000
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    assert by_code["MID-1"]["past_life"] is True
    assert by_code["NEW-1"]["remaining_life_percent"] == 80.0


def test_filters_and_limit(store: Store) -> None:
    _seed(store)
    north = age_profile(store, as_of=AS_OF, depot_code="NORTH")
    assert north["totals"]["asset_count"] == 2
    assert north["totals"]["excluded_not_in_service"] == 1
    assert [row["depot_code"] for row in north["by_depot"]] == ["NORTH"]
    power = age_profile(store, as_of=AS_OF, category_code="POWER")
    assert [entry["asset_code"] for entry in power["assets"]] == ["OLD-1", "RET-1", "NEW-1"]
    limited = age_profile(store, as_of=AS_OF, limit=2)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["OLD-1", "RET-1"]
    assert limited["assets_truncated"] is True
    assert limited["totals"]["asset_count"] == 5
    with raises_code(NotFoundError, "depot_not_found"):
        age_profile(store, as_of=AS_OF, depot_code="WEST")
    with raises_code(NotFoundError, "category_not_found"):
        age_profile(store, as_of=AS_OF, category_code="HEAT")


def test_single_asset_rank_and_rows(store: Store) -> None:
    _seed(store)
    entry = asset_age(store, "MID-1", as_of=AS_OF)
    assert entry["age_rank"] == 3
    assert entry["fleet_asset_count"] == 5
    assert entry["age_days"] == 1826.0
    assert entry["as_of"] == AS_OF
    rows = age_rows(age_profile(store, as_of=AS_OF))
    assert rows[0] == {
        "asset_code": "OLD-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "status": "available",
        "in_service_at": "2016-07-01T09:00:00Z",
        "age_days": 3652.0,
        "age_years": 10.01,
        "band": "over_10y",
        "replacement_cents": 1_000_000,
        "meter_hours": 5000,
        "past_life": True,
        "remaining_life_percent": -0.05,
    }
    with raises_code(ValidationError, "bad_report"):
        age_rows({"assets": [{"asset_code": "OLD-1"}]})
    with raises_code(NotFoundError, "asset_not_found"):
        asset_age(store, "NOPE-1", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_age(store, "FUTURE-1", as_of=AS_OF)


def test_offset_equivalence_and_read_only(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    plain = age_profile(store, as_of=AS_OF)
    offset = age_profile(store, as_of="2026-07-01T11:00:00+02:00")
    assert offset == plain
    assert audit_count(store) == before


def test_empty_store(store: Store) -> None:
    report = age_profile(store, as_of=AS_OF)
    assert report["assets"] == []
    assert report["cohorts"] == []
    totals = report["totals"]
    assert totals["asset_count"] == 0
    assert totals["mean_age_days"] is None
    assert totals["median_age_days"] is None
    assert totals["value_weighted_mean_age_days"] is None
    assert totals["past_life_share_percent"] is None
    assert totals["oldest_asset_code"] is None
    assert all(band["asset_count"] == 0 for band in report["bands"])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"life_years": 0},
        {"life_years": 51},
        {"life_years": True},
        {"life_years": 10**5000},
        {"limit": 0},
        {"limit": 1001},
        {"limit": 10**5000},
    ],
)
def test_bad_terms_refused(store: Store, kwargs: dict[str, object]) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_int"):
        age_profile(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]


def test_bad_instants_refused(store: Store) -> None:
    _seed(store)
    with raises_code(ValidationError, "bad_time"):
        age_profile(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        age_profile(store, as_of=datetime(2026, 7, 1, 9, 0, 0))
    with raises_code(ValidationError, "bad_time"):
        age_profile(store, as_of=datetime(2026, 7, 1, 9, 0, 0, 500, tzinfo=timezone.utc))
