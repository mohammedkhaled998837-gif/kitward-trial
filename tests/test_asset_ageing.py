"""Asset idle ageing, exact from last-return instants."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from conftest import (
    audit_count,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_returned_rental,
    raises_code,
)
from kitward.asset_ageing import ageing_report, ageing_rows, asset_ageing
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
    daily_rate_cents: int = 10_000,
    status: str = "available",
) -> int:
    asset_id = insert_asset(
        store,
        code,
        depot_id,
        category_id,
        replacement_cents=replacement_cents,
        daily_rate_cents=daily_rate_cents,
        status=status,
    )
    store.connection.execute(
        "UPDATE assets SET created_at = ? WHERE id = ?", (in_service_at, asset_id)
    )
    return asset_id


def _returned(
    store: Store, rental_id: int, customer_id: int, asset_id: int, returned_at: str
) -> None:
    checked_out = (
        datetime.fromisoformat(returned_at.replace("Z", "+00:00")) - timedelta(days=2)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        [asset_id],
        checked_out_at=checked_out,
        due_at=returned_at,
        deposit_held_cents=0,
    )


def _seed(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    customer = insert_customer(store, "CUST-1")
    dead = _asset(
        store, "DEAD-1", north, power, "2024-01-01T09:00:00Z", replacement_cents=1_000_000
    )
    dormant = _asset(
        store,
        "DORMANT-1",
        south,
        tool,
        "2025-01-01T09:00:00Z",
        replacement_cents=500_000,
        daily_rate_cents=5_000,
    )
    stale = _asset(store, "STALE-1", north, tool, "2025-01-01T09:00:00Z", replacement_cents=400_000)
    ageing = _asset(
        store, "AGEING-1", north, power, "2025-01-01T09:00:00Z", replacement_cents=300_000
    )
    fresh = _asset(
        store, "FRESH-1", south, power, "2025-01-01T09:00:00Z", replacement_cents=200_000
    )
    out = _asset(store, "OUT-1", south, tool, "2025-01-01T09:00:00Z", replacement_cents=250_000)
    _asset(store, "NEVER-1", north, power, "2026-01-01T09:00:00Z", replacement_cents=600_000)
    _asset(store, "BABY-1", south, tool, "2026-06-15T09:00:00Z", replacement_cents=100_000)
    _asset(
        store,
        "RET-1",
        south,
        power,
        "2020-01-01T09:00:00Z",
        replacement_cents=700_000,
        status="retired",
    )
    _asset(store, "FUTURE-1", north, power, "2027-01-01T09:00:00Z", replacement_cents=800_000)
    _returned(store, 1, customer, dead, "2025-06-01T09:00:00Z")  # 395 idle days
    _returned(store, 2, customer, dormant, "2026-01-01T09:00:00Z")  # 181
    _returned(store, 3, customer, stale, "2026-03-03T09:00:00Z")  # 120
    _returned(store, 4, customer, ageing, "2026-04-02T09:00:00Z")  # exactly 90
    _returned(store, 5, customer, fresh, "2026-06-01T09:00:00Z")  # exactly 30
    # Still out at as_of: checked out before it, due after it.
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (6, ?, '2026-06-20T09:00:00Z', '2026-07-05T09:00:00Z', 'fulfilled', "
            "'2026-06-01T09:00:00Z')",
            (customer,),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (6, ?, 10000, 0)",
            (out,),
        )
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (6, 6, '2026-06-20T09:00:00Z', "
            "'2026-07-05T09:00:00Z', NULL, 'out', 0, '2026-06-20T09:00:00Z')"
        )
    insert_maintenance_order(
        store, stale, "2026-05-31T09:00:00Z", "done", 5_000, ends_at="2026-06-01T09:00:00Z"
    )
    store.connection.execute(
        "INSERT INTO inspections(asset_id, rental_id, result, damage_cents, created_at) "
        "VALUES (?, 1, 'fail', 1000, '2025-06-02T09:00:00Z')",
        (dead,),
    )


def test_ageing_exact_buckets_and_totals(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = ageing_report(store, as_of=AS_OF)
    assert audit_count(store) == before  # read-only
    assert report["as_of"] == AS_OF
    assert report["stale_days"] == 90
    # Stalest first; the 181-day tie breaks by replacement value.
    assert [entry["asset_code"] for entry in report["assets"]] == [
        "DEAD-1",
        "NEVER-1",
        "DORMANT-1",
        "STALE-1",
        "AGEING-1",
        "FRESH-1",
        "BABY-1",
        "OUT-1",
    ]
    by_code = {entry["asset_code"]: entry for entry in report["assets"]}
    dead = by_code["DEAD-1"]
    assert dead["bucket"] == "dead"
    assert dead["idle_days"] == 395.0
    assert dead["idle_basis"] == "last_return"
    assert dead["stale"] is True
    assert dead["action"] == "redeploy_or_dispose"
    assert dead["next_bucket"] is None
    assert dead["forgone_list_cents"] == 3_950_000
    assert dead["last_inspection_result"] == "fail"
    assert dead["days_since_inspection"] == 394.0
    assert dead["days_since_service"] is None
    assert "no_service_record" in dead["reasons"]

    never = by_code["NEVER-1"]
    assert never["bucket"] == "never_hired"
    assert never["idle_basis"] == "in_service"
    assert never["idle_days"] == 181.0
    assert never["hire_count"] == 0
    assert never["last_return_at"] is None
    assert never["stale"] is True
    assert never["action"] == "first_hire_push"
    assert by_code["BABY-1"]["action"] == "onboard"
    assert by_code["BABY-1"]["stale"] is False

    assert by_code["DORMANT-1"]["bucket"] == "dormant"  # 181 > 180
    assert by_code["DORMANT-1"]["forgone_list_cents"] == 905_000
    assert by_code["STALE-1"]["bucket"] == "stale"
    assert by_code["STALE-1"]["action"] == "promote_or_transfer"
    assert by_code["STALE-1"]["days_since_service"] == 30.0
    # Exactly 90 idle days is ageing and not yet stale at threshold 90.
    assert by_code["AGEING-1"]["bucket"] == "ageing"
    assert by_code["AGEING-1"]["stale"] is False
    assert by_code["AGEING-1"]["next_bucket"] == "stale"
    assert by_code["AGEING-1"]["next_bucket_at"] == "2026-07-01T09:00:01Z"
    # Exactly 30 idle days is fresh.
    assert by_code["FRESH-1"]["bucket"] == "fresh"
    assert by_code["FRESH-1"]["next_bucket_at"] == "2026-07-01T09:00:01Z"
    out = by_code["OUT-1"]
    assert out["bucket"] == "out_on_hire"
    assert out["idle_days"] == 0.0
    assert out["forgone_list_cents"] == 0
    assert out["hire_count"] == 1
    assert out["completed_hire_count"] == 0

    totals = report["totals"]
    assert totals["asset_count"] == 8
    assert totals["out_on_hire_count"] == 1
    assert totals["never_hired_count"] == 2
    assert totals["stale_count"] == 4
    assert totals["stale_share_percent"] == 50.0
    assert totals["replacement_cents"] == 3_350_000
    assert totals["capital_at_risk_cents"] == 2_500_000
    assert totals["capital_at_risk_share_percent"] == 74.63
    assert totals["mean_idle_days"] == 144.71  # 1013 / 7 not-out assets
    assert totals["median_idle_days"] == 120.0
    assert totals["max_idle_days"] == 395.0
    assert totals["forgone_list_cents"] == 9_225_000
    assert totals["stalest_asset_code"] == "DEAD-1"
    assert totals["excluded_not_in_service"] == 1
    assert totals["excluded_retired_count"] == 1
    assert totals["excluded_lost_count"] == 0
    assert totals["excluded_replacement_cents"] == 700_000


def test_buckets_and_rollups_reconcile(store: Store) -> None:
    _seed(store)
    report = ageing_report(store, as_of=AS_OF)
    buckets = {bucket["bucket"]: bucket for bucket in report["buckets"]}
    assert [bucket["bucket"] for bucket in report["buckets"]] == [
        "out_on_hire",
        "never_hired",
        "fresh",
        "ageing",
        "stale",
        "dormant",
        "dead",
    ]
    assert buckets["never_hired"]["asset_count"] == 2
    assert buckets["never_hired"]["share_percent"] == 25.0
    assert buckets["dead"]["replacement_share_percent"] == 29.85
    for view in ("buckets", "by_depot", "by_category", "by_status"):
        assert sum(row["asset_count"] for row in report[view]) == 8
        assert sum(row["replacement_cents"] for row in report[view]) == 3_350_000
        assert sum(row["stale_count"] for row in report[view]) == 4
    north = next(row for row in report["by_depot"] if row["depot_code"] == "NORTH")
    assert north["asset_count"] == 4
    assert north["stale_count"] == 3
    assert north["stale_replacement_cents"] == 2_000_000


def test_filters_limit_threshold_and_single(store: Store) -> None:
    _seed(store)
    north = ageing_report(store, as_of=AS_OF, depot_code="NORTH")
    assert north["totals"]["asset_count"] == 4
    assert [row["depot_code"] for row in north["by_depot"]] == ["NORTH"]
    limited = ageing_report(store, as_of=AS_OF, limit=2)
    assert [entry["asset_code"] for entry in limited["assets"]] == ["DEAD-1", "NEVER-1"]
    assert limited["assets_truncated"] is True
    assert limited["totals"]["asset_count"] == 8  # totals ignore the cap
    tighter = ageing_report(store, as_of=AS_OF, stale_days=30)
    assert tighter["totals"]["stale_count"] == 5  # AGEING-1 joins at 90 > 30
    single = asset_ageing(store, "NEVER-1", as_of=AS_OF)
    assert single["ageing_rank"] == 2
    assert single["fleet_asset_count"] == 8
    retired = asset_ageing(store, "RET-1", as_of=AS_OF)
    assert retired["ageing_rank"] is None
    assert retired["bucket"] == "never_hired"
    rows = ageing_rows(report=ageing_report(store, as_of=AS_OF))
    assert rows[0]["asset_code"] == "DEAD-1"
    assert rows[0]["forgone_list_cents"] == 3_950_000
    with raises_code(NotFoundError, "depot_not_found"):
        ageing_report(store, as_of=AS_OF, depot_code="NOPE")
    with raises_code(NotFoundError, "category_not_found"):
        ageing_report(store, as_of=AS_OF, category_code="NOPE")
    with raises_code(NotFoundError, "asset_not_found"):
        asset_ageing(store, "NOPE", as_of=AS_OF)
    with raises_code(ValidationError, "bad_time"):
        asset_ageing(store, "FUTURE-1", as_of=AS_OF)


def test_past_instant_and_offset_equivalence(store: Store) -> None:
    _seed(store)
    # At 2026-01-01 the dormant asset has just returned; later hires
    # are invisible, so it reads fresh with one completed hire.
    past = asset_ageing(store, "DORMANT-1", as_of="2026-01-01T09:00:00Z")
    assert past["idle_days"] == 0.0
    assert past["bucket"] == "fresh"
    assert past["completed_hire_count"] == 1
    offset = ageing_report(store, as_of="2026-07-01T11:00:00+02:00")
    assert offset["as_of"] == AS_OF
    assert offset["totals"] == ageing_report(store, as_of=AS_OF)["totals"]


def test_empty_store_and_validation(store: Store) -> None:
    report = ageing_report(store, as_of=AS_OF)
    assert report["assets"] == []
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["mean_idle_days"] is None
    assert report["totals"]["stale_share_percent"] is None
    assert report["totals"]["stalest_asset_code"] is None
    assert all(bucket["asset_count"] == 0 for bucket in report["buckets"])
    with raises_code(ValidationError, "bad_report"):
        ageing_rows({"assets": [{"nope": 1}]})
    with raises_code(ValidationError, "bad_time"):
        ageing_report(store, as_of="2026-07-01T09:00:00.500Z")
    with raises_code(ValidationError, "bad_time"):
        ageing_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0))  # naive

    class _NoOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> None:
            return None

        def tzname(self, dt: datetime | None) -> str:
            return "none"

        def dst(self, dt: datetime | None) -> None:
            return None

    with raises_code(ValidationError, "bad_time"):
        ageing_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0, tzinfo=_NoOffset()))
    aware = ageing_report(store, as_of=datetime(2026, 7, 1, 9, 0, 0, tzinfo=timezone.utc))
    assert aware["as_of"] == AS_OF
    for kwargs in (
        {"stale_days": 0},
        {"stale_days": True},
        {"limit": 0},
        {"limit": 1001},
    ):
        with raises_code(ValidationError, "bad_int"):
            ageing_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
    # Absurd digit counts are refused without rendering the value.
    with pytest.raises(ValidationError) as caught:
        ageing_report(store, as_of=AS_OF, limit=10**5000)
    assert caught.value.code == "bad_int"
    assert "1000" in str(caught.value)
