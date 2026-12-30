"""Replacement planning: age, upkeep ratio and downtime, exact."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_category, insert_depot
from kitward import asset_replacement
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc
AS_OF = "2026-01-01T00:00:00Z"


def make_asset(
    store: Store,
    code: str,
    *,
    replacement_cents: int,
    created_at: str,
    depot_code: str = "NORTH",
    category_code: str = "POWER",
    status: str = "available",
) -> int:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_code,))
    category_id = int(category["id"]) if category else insert_category(store, category_code)
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, replacement_cents, status, created_at),
    )
    return int(cursor.lastrowid)


def make_order(
    store: Store,
    asset_id: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "done",
    cost_cents: int = 0,
) -> None:
    store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, 'repair', ?, ?, ?, ?, ?)",
        (asset_id, starts_at, ends_at, status, cost_cents, starts_at),
    )


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def seed_fleet(store: Store) -> None:
    # OLD-1: exactly one planning year old at AS_OF with life_years=1,
    # upkeep half its replacement price, 36.5 of 365 days down.
    old = make_asset(store, "OLD-1", replacement_cents=100000, created_at="2025-01-01T00:00:00Z")
    make_order(store, old, "2025-02-01T00:00:00Z", "2025-03-09T12:00:00Z", cost_cents=30000)
    make_order(store, old, "2025-06-01T00:00:00Z", "2025-06-01T00:00:01Z", cost_cents=20000)
    # Overlapping in-progress order adds no downtime past the merge and
    # its cost never counts (not done).
    make_order(
        store,
        old,
        "2025-02-15T00:00:00Z",
        "2025-02-20T00:00:00Z",
        status="in_progress",
        cost_cents=99999,
    )
    # NEW-1: half a year old, no upkeep at all.
    make_asset(
        store,
        "NEW-1",
        replacement_cents=200000,
        created_at="2025-07-03T00:00:00Z",
        depot_code="SOUTH",
    )
    # DEAD-1: ancient and expensive, but retired -- never a candidate.
    dead = make_asset(
        store,
        "DEAD-1",
        replacement_cents=50000,
        created_at="2020-01-01T00:00:00Z",
        status="retired",
    )
    make_order(store, dead, "2021-01-01T00:00:00Z", "2021-02-01T00:00:00Z", cost_cents=60000)
    # FUTURE-1: not in service yet at AS_OF.
    make_asset(store, "FUTURE-1", replacement_cents=70000, created_at="2026-06-01T00:00:00Z")


def test_scores_candidates_and_budget_exact(store: Store) -> None:
    seed_fleet(store)
    report = asset_replacement.replacement_report(store, as_of=AS_OF, life_years=1)
    assert report["excluded_not_in_service"] == 1
    assert [asset["asset_code"] for asset in report["assets"]] == ["DEAD-1", "OLD-1", "NEW-1"]

    old = entry(report, "OLD-1")
    assert old["age_days"] == 365
    assert old["age_score"] == 100.0
    assert old["maintenance_orders"] == 2
    assert old["maintenance_cost_cents"] == 50000
    assert old["maintenance_cost_ratio_percent"] == 50.0
    assert old["maintenance_cost_score"] == 50.0
    # 36.5 days + 1 second of downtime over 365 days: 10.0 percent.
    assert old["downtime_seconds"] == 36 * 86400 + 43200 + 1
    assert old["downtime_percent"] == 10.0
    assert old["downtime_score"] == 50.0
    # 0.40*100 + 0.35*50 + 0.25*50 = 70.0 exactly.
    assert old["replacement_score"] == 70.0
    assert old["band"] == "plan"
    assert old["candidate"] is True
    assert old["reasons"] == [
        "age_at_or_past_life",
        "maintenance_cost_high",
        "downtime_high",
        "score_at_or_above_threshold",
    ]

    new = entry(report, "NEW-1")
    assert new["age_days"] == 182
    assert new["age_score"] == 49.86
    assert new["maintenance_cost_ratio_percent"] == 0.0
    assert new["downtime_percent"] == 0.0
    assert new["replacement_score"] == 19.95
    assert new["band"] == "monitor"
    assert new["candidate"] is False
    assert new["reasons"] == []

    dead = entry(report, "DEAD-1")
    assert dead["age_score"] == 100.0
    assert dead["maintenance_cost_ratio_percent"] == 120.0
    assert dead["maintenance_cost_score"] == 100.0
    assert dead["candidate"] is False

    assert report["candidates"] == ["OLD-1"]
    assert report["candidate_count"] == 1
    assert report["candidate_budget_cents"] == 100000
    assert report["by_depot"] == [
        {
            "depot_code": "NORTH",
            "asset_count": 2,
            "candidate_count": 1,
            "candidate_budget_cents": 100000,
        },
        {
            "depot_code": "SOUTH",
            "asset_count": 1,
            "candidate_count": 0,
            "candidate_budget_cents": 0,
        },
    ]
    assert report["by_category"] == [
        {
            "category_code": "POWER",
            "asset_count": 3,
            "candidate_count": 1,
            "candidate_budget_cents": 100000,
        }
    ]


def test_min_score_and_life_years_move_the_line(store: Store) -> None:
    seed_fleet(store)
    strict = asset_replacement.replacement_report(store, as_of=AS_OF, life_years=1, min_score=71)
    assert strict["candidates"] == []
    assert entry(strict, "OLD-1")["band"] == "plan"
    # Ten-year life: OLD-1 is a tenth through its life, score drops.
    long_life = asset_replacement.replacement_report(store, as_of=AS_OF, life_years=10)
    old = entry(long_life, "OLD-1")
    assert old["age_score"] == 10.0
    # 0.40*10 + 0.35*50 + 0.25*50 = 34.0.
    assert old["replacement_score"] == 34.0
    assert old["candidate"] is False


def test_zero_replacement_cost_ratio_is_none_not_invented(store: Store) -> None:
    free = make_asset(store, "FREE-1", replacement_cents=0, created_at="2025-01-01T00:00:00Z")
    make_order(store, free, "2025-03-01T00:00:00Z", "2025-03-02T00:00:00Z", cost_cents=5000)
    make_asset(store, "FREE-2", replacement_cents=0, created_at="2025-01-01T00:00:00Z")
    report = asset_replacement.replacement_report(store, as_of=AS_OF, life_years=1)
    spent = entry(report, "FREE-1")
    assert spent["maintenance_cost_ratio_percent"] is None
    assert spent["maintenance_cost_score"] == 100.0
    assert "maintenance_cost_high" in spent["reasons"]
    quiet = entry(report, "FREE-2")
    assert quiet["maintenance_cost_ratio_percent"] is None
    assert quiet["maintenance_cost_score"] == 0.0


def test_future_orders_and_downtime_clipping(store: Store) -> None:
    asset = make_asset(store, "GEN-1", replacement_cents=100000, created_at="2025-01-01T00:00:00Z")
    # Done order starting after as_of: neither cost nor downtime.
    make_order(store, asset, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", cost_cents=40000)
    # Order straddling as_of: downtime clipped at as_of, cost counted
    # because it started before.
    make_order(store, asset, "2025-12-30T00:00:00Z", "2026-01-10T00:00:00Z", cost_cents=10000)
    # Cancelled and scheduled orders contribute nothing.
    make_order(
        store,
        asset,
        "2025-05-01T00:00:00Z",
        "2025-06-01T00:00:00Z",
        status="cancelled",
        cost_cents=70000,
    )
    make_order(
        store,
        asset,
        "2025-07-01T00:00:00Z",
        "2025-08-01T00:00:00Z",
        status="scheduled",
        cost_cents=70000,
    )
    result = asset_replacement.asset_replacement(store, "GEN-1", as_of=AS_OF, life_years=1)
    assert result["maintenance_cost_cents"] == 10000
    assert result["downtime_seconds"] == 2 * 86400
    assert result["asset_code"] == "GEN-1"


def test_rows_and_read_only(store: Store) -> None:
    seed_fleet(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = asset_replacement.replacement_report(store, as_of=AS_OF, life_years=1)
    rows = asset_replacement.replacement_rows(report)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert rows[1] == {
        "asset_code": "OLD-1",
        "depot_code": "NORTH",
        "category_code": "POWER",
        "status": "available",
        "age_days": 365,
        "age_score": 100.0,
        "maintenance_cost_cents": 50000,
        "maintenance_cost_ratio_percent": 50.0,
        "downtime_percent": 10.0,
        "replacement_score": 70.0,
        "band": "plan",
        "candidate": True,
        "replacement_cents": 100000,
    }
    with pytest.raises(ValidationError) as caught:
        asset_replacement.replacement_rows({"assets": "nope"})
    assert caught.value.code == "bad_report"


def test_refusals(store: Store) -> None:
    seed_fleet(store)
    with pytest.raises(NotFoundError) as caught:
        asset_replacement.asset_replacement(store, "NOPE-1", as_of=AS_OF)
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        asset_replacement.asset_replacement(store, "FUTURE-1", as_of=AS_OF)
    assert caught.value.code == "bad_time"
    for kwargs, code in [
        ({"life_years": 0}, "bad_int"),
        ({"life_years": 51}, "bad_int"),
        ({"min_score": -1}, "bad_int"),
        ({"min_score": 101}, "bad_int"),
        ({"as_of": "2026-01-01T00:00:00.5Z"}, "bad_time"),
        ({"as_of": datetime(2026, 1, 1)}, "bad_time"),
    ]:
        with pytest.raises(ValidationError) as caught:
            asset_replacement.replacement_report(store, **kwargs)  # type: ignore[arg-type]
        assert caught.value.code == code


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = asset_replacement.replacement_report(store, as_of="2026-01-01T02:00:00+02:00")
    assert report["as_of"] == AS_OF
    assert report["assets"] == []
    assert report["candidates"] == []
    assert report["candidate_budget_cents"] == 0
    assert report["by_band"] == {"replace_now": 0, "plan": 0, "monitor": 0}
