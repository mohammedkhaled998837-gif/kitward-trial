"""Asset condition: inspections, damage, photos, deterioration, exact."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

import pytest

from conftest import insert_category, insert_depot
from kitward import asset_condition
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

AS_OF = "2026-04-01T00:00:00Z"


def make_asset(
    store: Store,
    code: str,
    *,
    replacement_cents: int = 100000,
    created_at: str = "2025-01-01T00:00:00Z",
    depot_code: str = "NORTH",
    status: str = "available",
) -> int:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    category_id = int(category["id"]) if category else insert_category(store, "POWER")
    cursor = store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, replacement_cents, status, created_at),
    )
    return int(cursor.lastrowid)


def make_inspection(
    store: Store, asset_id: int, result: str, created_at: str, *, damage_cents: int = 0
) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, ?, ?)",
        (asset_id, result, damage_cents, created_at),
    )


def make_photo(
    store: Store,
    asset_id: int,
    kind: str,
    taken_at: str,
    *,
    rental_id: int | None = None,
    registered_at: str | None = None,
) -> None:
    detail = json.dumps(
        {
            "kind": kind,
            "reference": f"photos/{asset_id}-{kind}-{taken_at}.jpg",
            "taken_at": taken_at,
            "rental_id": rental_id,
            "note": "",
        },
        sort_keys=True,
    )
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', 'asset_photo.registered', 'asset', ?, ?, ?)",
        (asset_id, detail, registered_at or taken_at),
    )


def make_returned_rental(store: Store, asset_id: int, returned_at: str) -> int:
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
        "VALUES (?, '2026-03-01T00:00:00Z', '2026-03-10T00:00:00Z', 'fulfilled', "
        "'2026-02-20T00:00:00Z')",
        (customer_id,),
    )
    reservation_id = int(cursor.lastrowid)
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (?, ?, 10000, 50000)",
        (reservation_id, asset_id),
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-03-01T00:00:00Z', "
        "'2026-03-10T00:00:00Z', ?, 'returned', '2026-03-01T00:00:00Z')",
        (reservation_id, returned_at),
    )
    return int(cursor.lastrowid)


def entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def seed_fleet(store: Store) -> None:
    good = make_asset(store, "GOOD-1")
    make_inspection(store, good, "pass", "2025-12-01T00:00:00Z")
    make_inspection(store, good, "pass", "2026-03-01T00:00:00Z")
    make_photo(store, good, "inspection", "2026-03-01T00:00:00Z")
    # An unreadable marker satisfies nothing and is only counted.
    store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES ('tester', 'asset_photo.registered', 'asset', ?, 'not json', "
        "'2026-03-02T00:00:00Z')",
        (good,),
    )

    bad = make_asset(store, "BAD-1", depot_code="SOUTH")
    make_inspection(store, bad, "pass", "2025-12-15T00:00:00Z")
    make_inspection(store, bad, "fail", "2026-03-15T00:00:00Z", damage_cents=10000)
    rental_id = make_returned_rental(store, bad, "2026-03-10T00:00:00Z")
    make_photo(store, bad, "checkout", "2026-03-01T00:00:00Z", rental_id=rental_id)
    store.connection.execute(
        "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
        "assessed_cents, created_at) VALUES (?, ?, 'assessed', 30000, 15000, "
        "'2026-03-20T00:00:00Z')",
        (rental_id, bad),
    )

    mid = make_asset(store, "MID-1", replacement_cents=0)
    make_photo(store, mid, "inspection", "2025-12-01T00:00:00Z")

    unknown = make_asset(store, "UNKNOWN-1")
    del unknown

    new = make_asset(store, "NEW-1", created_at="2026-03-01T00:00:00Z")
    make_inspection(store, new, "pass", "2026-03-15T00:00:00Z")
    make_photo(store, new, "inspection", "2026-03-15T00:00:00Z")

    make_asset(store, "FUTURE-1", created_at="2026-05-01T00:00:00Z")


def test_scores_bands_and_deterioration_exact(store: Store) -> None:
    seed_fleet(store)
    report = asset_condition.condition_report(store, as_of=AS_OF)
    assert report["excluded_not_in_service"] == 1
    assert report["unreadable_photo_records"] == 1
    assert [asset["asset_code"] for asset in report["assets"]] == [
        "BAD-1",
        "UNKNOWN-1",
        "MID-1",
        "GOOD-1",
        "NEW-1",
    ]
    assert report["average_score"] == 77.0
    assert report["by_band"] == {"good": 3, "fair": 1, "poor": 0, "critical": 1}
    assert report["deteriorating"] == ["BAD-1"]

    bad = entry(report, "BAD-1")
    # Inspections 30 + 1/2*15; damage max(10000, 15000) = 15% of
    # replacement, doubled; photos 1/2 sides * 15 + 5.
    assert bad["inspection_deduction"] == 37.5
    assert bad["inspection_damage_cents"] == 10000
    assert bad["claim_damage_cents"] == 15000
    assert bad["damage_cents"] == 15000
    assert bad["damage_ratio_percent"] == 15.0
    assert bad["damage_deduction"] == 30.0
    assert bad["returned_lines"] == 1
    assert bad["missing_photo_sides"] == 1
    assert bad["photo_sides"] == 2
    assert bad["photo_deduction"] == 12.5
    assert bad["condition_score"] == 20.0
    assert bad["band"] == "critical"
    # Ninety days earlier only the December pass existed: 100 - 5.
    assert bad["previous_score"] == 95.0
    assert bad["score_change"] == -75.0
    assert bad["deteriorating"] is True
    assert bad["reasons"] == [
        "latest_inspection_failed",
        "inspection_failures_in_window",
        "damage_in_window",
        "missing_condition_photos",
        "no_inspection_photo",
        "deteriorating",
    ]

    unknown = entry(report, "UNKNOWN-1")
    assert unknown["condition_score"] == 80.0
    assert unknown["band"] == "fair"
    assert unknown["latest_inspection_result"] is None
    assert unknown["score_change"] == 0.0

    mid = entry(report, "MID-1")
    assert mid["condition_score"] == 85.0
    assert mid["band"] == "good"
    assert mid["damage_ratio_percent"] is None

    good = entry(report, "GOOD-1")
    assert good["condition_score"] == 100.0
    assert good["previous_score"] == 95.0
    assert good["score_change"] == 5.0

    new = entry(report, "NEW-1")
    assert new["condition_score"] == 100.0
    assert new["previous_score"] is None
    assert new["score_change"] is None
    assert new["deteriorating"] is False

    assert report["by_depot"] == [
        {"depot_code": "NORTH", "asset_count": 4, "deteriorating_count": 0, "critical_count": 0},
        {"depot_code": "SOUTH", "asset_count": 1, "deteriorating_count": 1, "critical_count": 1},
    ]


def test_deterioration_list_and_threshold(store: Store) -> None:
    seed_fleet(store)
    listed = asset_condition.deterioration_list(store, as_of=AS_OF)
    assert listed["deteriorating"] == ["BAD-1"]
    assert listed["deteriorating_count"] == 1
    assert listed["assets"][0]["score_change"] == -75.0
    # A threshold steeper than the exact fall lists nothing.
    steep = asset_condition.deterioration_list(store, as_of=AS_OF, deterioration_threshold=76)
    assert steep["deteriorating"] == []
    single = asset_condition.asset_condition(store, "BAD-1", as_of=AS_OF)
    assert single["condition_score"] == 20.0
    assert single["deteriorating"] is True


def test_window_boundary_and_late_photo_registration(store: Store) -> None:
    asset = make_asset(store, "GEN-1")
    # Exactly at the window start (exclusive): invisible.
    make_inspection(store, asset, "fail", "2025-04-01T00:00:00Z", damage_cents=50000)
    # Exactly at as_of (inclusive): counted.
    make_inspection(store, asset, "pass", AS_OF)
    # Taken in the window but registered after as_of: cannot rewrite it.
    make_photo(
        store,
        asset,
        "inspection",
        "2026-03-01T00:00:00Z",
        registered_at="2026-04-02T00:00:00Z",
    )
    result = asset_condition.asset_condition(store, "GEN-1", as_of=AS_OF)
    assert result["inspection_count"] == 1
    assert result["inspection_failures"] == 0
    assert result["damage_cents"] == 0
    assert result["inspection_photos"] == 0
    assert result["condition_score"] == 95.0


def test_rejected_claim_and_zero_replacement_damage(store: Store) -> None:
    asset = make_asset(store, "FREE-1", replacement_cents=0)
    make_inspection(store, asset, "pass", "2026-03-01T00:00:00Z", damage_cents=100)
    make_photo(store, asset, "inspection", "2026-03-01T00:00:00Z")
    rental_id = make_returned_rental(store, asset, "2026-03-10T00:00:00Z")
    make_photo(store, asset, "checkout", "2026-03-01T00:00:00Z", rental_id=rental_id)
    make_photo(store, asset, "return", "2026-03-10T00:00:00Z", rental_id=rental_id)
    store.connection.execute(
        "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
        "assessed_cents, created_at) VALUES (?, ?, 'rejected', 90000, 90000, "
        "'2026-03-20T00:00:00Z')",
        (rental_id, asset),
    )
    result = asset_condition.asset_condition(store, "FREE-1", as_of=AS_OF)
    assert result["claim_damage_cents"] == 0
    assert result["damage_cents"] == 100
    assert result["damage_ratio_percent"] is None
    assert result["damage_deduction"] == 35.0
    assert result["missing_photo_sides"] == 0
    assert result["condition_score"] == 65.0
    assert result["band"] == "poor"


def test_rows_and_read_only(store: Store) -> None:
    seed_fleet(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = asset_condition.condition_report(store, as_of=AS_OF)
    rows = asset_condition.condition_rows(report)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert rows[0] == {
        "asset_code": "BAD-1",
        "depot_code": "SOUTH",
        "category_code": "POWER",
        "status": "available",
        "condition_score": 20.0,
        "band": "critical",
        "previous_score": 95.0,
        "score_change": -75.0,
        "deteriorating": True,
        "inspection_count": 2,
        "inspection_failures": 1,
        "damage_cents": 15000,
        "missing_photo_sides": 1,
    }
    with pytest.raises(ValidationError) as caught:
        asset_condition.condition_rows({"assets": "nope"})
    assert caught.value.code == "bad_report"


def test_refusals(store: Store) -> None:
    seed_fleet(store)
    with pytest.raises(NotFoundError) as caught:
        asset_condition.asset_condition(store, "NOPE-1", as_of=AS_OF)
    assert caught.value.code == "asset_not_found"
    with pytest.raises(ValidationError) as caught:
        asset_condition.asset_condition(store, "FUTURE-1", as_of=AS_OF)
    assert caught.value.code == "bad_time"
    for kwargs, code in [
        ({"window_days": 0}, "bad_int"),
        ({"window_days": 3651}, "bad_int"),
        ({"compare_days": 0}, "bad_int"),
        ({"deterioration_threshold": 0}, "bad_int"),
        ({"deterioration_threshold": 101}, "bad_int"),
        ({"as_of": "2026-04-01T00:00:00.5Z"}, "bad_time"),
        ({"as_of": datetime(2026, 4, 1)}, "bad_time"),
    ]:
        with pytest.raises(ValidationError) as caught:
            asset_condition.condition_report(store, **kwargs)  # type: ignore[arg-type]
        assert caught.value.code == code


def test_empty_store_and_offset_equivalence(store: Store) -> None:
    report = asset_condition.condition_report(store, as_of="2026-04-01T02:00:00+02:00")
    assert report["as_of"] == AS_OF
    assert report["assets"] == []
    assert report["average_score"] is None
    assert report["deteriorating"] == []
    assert report["by_band"] == {"good": 0, "fair": 0, "poor": 0, "critical": 0}
