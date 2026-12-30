"""Asset health index: five exact components, bands and worklists."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_category, insert_depot
from kitward import asset_health_index
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-07-01T00:00:00Z"


def make_asset(
    store: Store,
    code: str,
    *,
    created_at: str = "2025-07-01T00:00:00Z",
    depot_code: str = "NORTH",
    status: str = "available",
    replacement_cents: int = 100000,
    meter_hours: int = 0,
    service_interval_hours: int | None = None,
    last_service_meter: int = 0,
) -> int:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    category_id = int(category["id"]) if category else insert_category(store, "POWER")
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, meter_hours, service_interval_hours, "
        "last_service_meter, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?, ?, ?, ?)",
        (
            code,
            f"Asset {code}",
            category_id,
            depot_id,
            replacement_cents,
            meter_hours,
            service_interval_hours,
            last_service_meter,
            status,
            created_at,
        ),
    )
    return int(cursor.lastrowid)


def make_inspection(
    store: Store, asset_id: int, result: str, created_at: str, *, damage_cents: int = 0
) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, ?, ?)",
        (asset_id, result, damage_cents, created_at),
    )


def make_claim(
    store: Store,
    asset_id: int,
    created_at: str,
    *,
    claimed_cents: int,
    assessed_cents: int | None = None,
    status: str = "assessed",
) -> None:
    customer = store.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")
    if customer is None:
        cursor = store.connection.execute(
            "INSERT INTO customers(code, name, created_at) VALUES ('CUST-1', 'Customer', ?)",
            ("2025-01-01T00:00:00Z",),
        )
        customer_id = int(cursor.lastrowid)
    else:
        customer_id = int(customer["id"])
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, '2026-01-01T00:00:00Z', '2026-01-10T00:00:00Z', 'fulfilled', "
        "'2025-12-20T00:00:00Z')",
        (customer_id,),
    )
    reservation_id = int(cursor.lastrowid)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-01-01T00:00:00Z', "
        "'2026-01-10T00:00:00Z', '2026-01-10T00:00:00Z', 'returned', "
        "'2026-01-01T00:00:00Z')",
        (reservation_id,),
    )
    store.connection.execute(
        "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, assessed_cents, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (int(cursor.lastrowid), asset_id, status, claimed_cents, assessed_cents, created_at),
    )


def make_order(
    store: Store, asset_id: int, status: str, starts_at: str, ends_at: str, created_at: str
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "created_at) VALUES (?, 'service', ?, ?, ?, ?)",
        (asset_id, starts_at, ends_at, status, created_at),
    )


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def seed_fleet(store: Store) -> None:
    healthy = make_asset(store, "HEALTHY-1", meter_hours=50, service_interval_hours=100)
    make_inspection(store, healthy, "pass", "2026-06-01T00:00:00Z")

    mid = make_asset(store, "MID-1", created_at="2021-07-01T00:00:00Z")
    make_inspection(store, mid, "pass", "2025-07-02T00:00:00Z", damage_cents=25000)
    make_claim(store, mid, "2026-02-01T00:00:00Z", claimed_cents=30000, assessed_cents=10000)
    store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, last_done_at, "
        "created_at) VALUES (?, 'annual', 100, '2026-03-23T00:00:00Z', "
        "'2026-01-01T00:00:00Z')",
        (mid,),
    )
    make_order(
        store,
        mid,
        "scheduled",
        "2026-06-01T00:00:00Z",
        "2026-06-05T00:00:00Z",
        "2026-05-01T00:00:00Z",
    )
    make_order(
        store,
        mid,
        "scheduled",
        "2026-08-01T00:00:00Z",
        "2026-08-05T00:00:00Z",
        "2026-06-01T00:00:00Z",
    )

    critical = make_asset(
        store,
        "CRITICAL-1",
        created_at="2015-07-01T00:00:00Z",
        depot_code="SOUTH",
        status="maintenance",
    )
    make_claim(store, critical, "2026-03-01T00:00:00Z", claimed_cents=60000, status="open")
    make_order(
        store,
        critical,
        "in_progress",
        "2026-05-01T00:00:00Z",
        "2026-06-01T00:00:00Z",
        "2026-04-01T00:00:00Z",
    )
    make_order(
        store,
        critical,
        "scheduled",
        "2026-06-15T00:00:00Z",
        "2026-06-20T00:00:00Z",
        "2026-06-01T00:00:00Z",
    )

    retired = make_asset(store, "RETIRED-1", depot_code="SOUTH", status="retired")
    make_inspection(store, retired, "fail", "2026-06-01T00:00:00Z")

    make_asset(store, "FUTURE-1", created_at="2026-07-02T00:00:00Z")


def test_health_index_exact_components_and_totals(store: Store) -> None:
    seed_fleet(store)
    audit_before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = asset_health_index.health_report(store, as_of=AS_OF)
    audit_after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert audit_before is not None and audit_after is not None
    assert audit_after["n"] == audit_before["n"]

    assert [asset["asset_code"] for asset in report["assets"]] == [
        "CRITICAL-1",
        "MID-1",
        "RETIRED-1",
        "HEALTHY-1",
    ]
    healthy = entry(report, "HEALTHY-1")
    assert healthy["health_score"] == 93.5
    assert healthy["band"] == "healthy"
    assert healthy["rank"] == 4
    assert healthy["components"] == {
        "inspection": {"score": 25.0, "max": 25},
        "damage": {"score": 20.0, "max": 20},
        "service": {"score": 15.0, "max": 20},
        "maintenance": {"score": 20.0, "max": 20},
        "age": {"score": 13.5, "max": 15},
    }
    assert healthy["worst_service_ratio_percent"] == 50.0
    assert healthy["reasons"] == []

    mid = entry(report, "MID-1")
    # 15 inspection + 10 damage + 10 service + 8 maintenance
    # + 15 * 1824/3650 age = 50.4958..., presented 50.5.
    assert mid["health_score"] == 50.5
    assert mid["band"] == "at_risk"
    assert mid["components"]["age"]["score"] == 7.5
    assert mid["damage_cents"] == 25000
    assert mid["claim_damage_cents"] == 10000
    assert mid["damage_ratio_percent"] == 25.0
    assert mid["service_due"] is True
    assert mid["worst_service_ratio_percent"] == 100.0
    assert mid["overdue_maintenance_orders"] == 1
    assert mid["upcoming_maintenance_orders"] == 1
    assert mid["oldest_overdue_seconds"] == 30 * 86_400
    assert mid["reasons"] == [
        "stale_inspection",
        "damage_in_window",
        "service_due",
        "maintenance_overdue",
        "maintenance_scheduled",
    ]

    critical = entry(report, "CRITICAL-1")
    assert critical["health_score"] == 10.0
    assert critical["band"] == "critical"
    assert critical["components"]["service"]["score"] == 10.0
    assert critical["past_life"] is True
    assert critical["reasons"] == [
        "no_inspection",
        "damage_in_window",
        "no_service_signal",
        "maintenance_overdue",
        "past_life",
    ]

    retired = entry(report, "RETIRED-1")
    assert retired["health_score"] == 63.5
    assert retired["actionable"] is False

    assert report["asset_count"] == 4
    assert report["actionable_count"] == 3
    assert report["average_score"] == 54.37
    assert report["actionable_average_score"] == 51.33
    assert report["median_score"] == 57.0
    assert report["by_band"] == {"healthy": 1, "watch": 0, "at_risk": 2, "critical": 1}
    assert report["critical"] == ["CRITICAL-1"]
    assert report["attention"] == ["CRITICAL-1", "MID-1"]
    assert report["past_life_count"] == 1
    assert report["service_due_count"] == 1
    assert report["maintenance_overdue_asset_count"] == 2
    assert report["excluded_not_in_service"] == 1
    assert report["by_depot"] == [
        {
            "depot_code": "NORTH",
            "asset_count": 2,
            "actionable_count": 2,
            "average_score": 72.0,
            "critical_count": 0,
        },
        {
            "depot_code": "SOUTH",
            "asset_count": 2,
            "actionable_count": 1,
            "average_score": 36.75,
            "critical_count": 1,
        },
    ]


def test_filters_limit_single_and_rows(store: Store) -> None:
    seed_fleet(store)
    south = asset_health_index.health_report(store, as_of=AS_OF, depot_code="SOUTH")
    assert [asset["asset_code"] for asset in south["assets"]] == ["CRITICAL-1", "RETIRED-1"]
    limited = asset_health_index.health_report(store, as_of=AS_OF, limit=1)
    assert [asset["asset_code"] for asset in limited["assets"]] == ["CRITICAL-1"]
    assert limited["asset_count"] == 4
    assert limited["attention_count"] == 2

    single = asset_health_index.asset_health(store, "MID-1", as_of=AS_OF)
    assert single["rank"] == 2
    assert single["health_score"] == 50.5
    assert single["as_of"] == AS_OF

    rows = asset_health_index.health_rows(south)
    assert rows[0]["asset_code"] == "CRITICAL-1"
    assert rows[0]["inspection_score"] == 0.0
    assert rows[0]["maintenance_score"] == 0.0
    assert rows[1]["actionable"] is False

    offset = asset_health_index.health_report(store, as_of="2026-07-01T02:00:00+02:00")
    assert offset["assets"] == asset_health_index.health_report(store, as_of=AS_OF)["assets"]


def test_stale_pass_near_due_and_zero_replacement(store: Store) -> None:
    asset = make_asset(
        store,
        "OLD-1",
        replacement_cents=0,
        meter_hours=80,
        service_interval_hours=100,
    )
    make_inspection(store, asset, "pass", "2024-01-01T00:00:00Z", damage_cents=1)
    make_claim(store, asset, "2026-06-01T00:00:00Z", claimed_cents=1, status="open")
    report = asset_health_index.health_report(store, as_of=AS_OF)
    old = entry(report, "OLD-1")
    assert old["components"]["inspection"]["score"] == 5.0
    assert old["components"]["damage"]["score"] == 0.0
    assert old["damage_ratio_percent"] is None
    assert old["components"]["service"]["score"] == 12.0
    assert old["reasons"] == ["stale_inspection", "damage_in_window", "service_near_due"]


def test_empty_store(store: Store) -> None:
    report = asset_health_index.health_report(store, as_of=AS_OF)
    assert report["asset_count"] == 0
    assert report["average_score"] is None
    assert report["actionable_average_score"] is None
    assert report["median_score"] is None
    assert report["by_band"] == {"healthy": 0, "watch": 0, "at_risk": 0, "critical": 0}
    assert asset_health_index.health_rows(report) == []


def test_validation_matrix(store: Store) -> None:
    seed_fleet(store)
    with pytest.raises(ValidationError) as caught:
        asset_health_index.health_report(store, as_of="2026-07-01T00:00:00.500Z")
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        asset_health_index.health_report(store, as_of=datetime(2026, 7, 1))
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        asset_health_index.health_report(
            store, as_of=datetime(2026, 7, 1, 0, 0, 0, 1, tzinfo=timezone.utc)
        )
    assert caught.value.code == "bad_time"
    for kwargs in (
        {"window_days": 0},
        {"window_days": 3651},
        {"life_years": 51},
        {"limit": 0},
        {"limit": True},
        {"limit": 10**5000},
    ):
        with pytest.raises(ValidationError) as caught:
            asset_health_index.health_report(store, as_of=AS_OF, **kwargs)  # type: ignore[arg-type]
        assert caught.value.code == "bad_int"
    with pytest.raises(NotFoundError) as caught:
        asset_health_index.health_report(store, as_of=AS_OF, depot_code="NOWHERE")
    assert caught.value.code == "depot_not_found"
    with pytest.raises(NotFoundError) as caught:
        asset_health_index.health_report(store, as_of=AS_OF, category_code="NOWHERE")
    assert caught.value.code == "category_not_found"
    with pytest.raises(NotFoundError) as caught:
        asset_health_index.asset_health(store, "NOPE-1", as_of=AS_OF)
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        asset_health_index.asset_health(store, "FUTURE-1", as_of=AS_OF)
    assert caught.value.code == "bad_time"
    with pytest.raises(ValidationError) as caught:
        asset_health_index.health_rows({"assets": [{"asset_code": "X-1"}]})
    assert caught.value.code == "bad_report"
