"""Kit bundle pricing: exact bundle-vs-components preview and completeness."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    CREATED,
    START,
    ensure_depot_category,
    insert_asset,
    insert_maintenance,
    insert_transfer,
    raises_code,
    seed_fleet,
    set_asset_status,
    stamp,
)
from kitward import kit_pricing, pricing
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def _kit(store: Store, code: str, asset_ids: list[int]) -> None:
    with store.transaction() as conn:
        cursor = conn.execute(
            "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)",
            (code, f"Kit {code}", CREATED),
        )
        for asset_id in asset_ids:
            conn.execute(
                "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)",
                (cursor.lastrowid, asset_id),
            )


def _reservation(
    store: Store,
    reservation_id: int,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, ?, ?)",
            (reservation_id, stamp(starts), stamp(ends), status, CREATED),
        )
        conn.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            (reservation_id, asset_id),
        )


def test_percent_bundle_exact_vs_components(store: Store) -> None:
    seed_fleet(store, kits=True)
    result = kit_pricing.kit_price_preview(
        store, "KIT-A", START, START + timedelta(days=3), bundle_percent=15
    )
    assert result["kit_code"] == "KIT-A"
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-05T09:00:00Z"
    assert result["days"] == 3
    assert result["bundle"] == {"kind": "percent", "percent": 15, "daily_rate_cents": 11900}
    assert result["components"] == {
        "daily_rate_cents": 14000,
        "base_cents": 42000,
        "weekend_uplift_cents": 0,
        "discount_cents": 0,
        "rental_cents": 42000,
        "deposit_cents": 70000,
        "upfront_cents": 112000,
    }
    assert result["bundle_side"]["rental_cents"] == 35700
    assert result["bundle_side"]["deposit_cents"] == 70000
    assert result["bundle_side"]["upfront_cents"] == 105700
    assert result["saving_cents"] == 6300
    assert result["saving_percent"] == 15.0
    assert result["complete"] is True
    assert result["missing"] == []
    assert [
        (
            line["asset_code"],
            line["component_rental_cents"],
            line["bundle_rental_cents"],
            line["saving_cents"],
        )
        for line in result["lines"]
    ] == [("DRILL-1", 12000, 10200, 1800), ("GEN-1", 30000, 25500, 4500)]


def test_fixed_bundle_above_components_negative_saving_exact(store: Store) -> None:
    seed_fleet(store, kits=True)
    result = kit_pricing.kit_price_preview(
        store, "KIT-A", START, START + timedelta(days=2), bundle_daily_rate_cents=15000
    )
    assert result["bundle"] == {
        "kind": "fixed_daily",
        "percent": None,
        "daily_rate_cents": 15000,
    }
    assert result["components"]["rental_cents"] == 28000
    assert result["bundle_side"]["rental_cents"] == 30000
    assert result["saving_cents"] == -2000
    assert result["saving_percent"] == -7.14
    # Largest remainder: GEN-1's share carries the leftover cent.
    assert [line["bundle_rental_cents"] for line in result["lines"]] == [8571, 21429]
    assert [line["saving_cents"] for line in result["lines"]] == [-571, -1429]
    assert sum(line["saving_cents"] for line in result["lines"]) == -2000


def test_percent_rounds_once_per_day_and_allocation_ties_by_code(store: Store) -> None:
    depot_id, category_id = ensure_depot_category(store)
    small = insert_asset(
        store, "AAA-1", depot_id, category_id, daily_rate_cents=3333, deposit_cents=100
    )
    large = insert_asset(
        store, "BBB-1", depot_id, category_id, daily_rate_cents=6666, deposit_cents=200
    )
    _kit(store, "KIT-ODD", [large, small])
    result = kit_pricing.kit_price_preview(
        store, "KIT-ODD", START, START + timedelta(days=3), bundle_percent=10
    )
    # 10% of 9,999 is 999.9, rounded to 1,000 once per day.
    assert result["bundle"]["daily_rate_cents"] == 8999
    assert result["components"]["rental_cents"] == 29997
    assert result["bundle_side"]["rental_cents"] == 26997
    assert result["saving_cents"] == 3000
    assert result["saving_percent"] == 10.0
    assert [line["component_rental_cents"] for line in result["lines"]] == [9999, 19998]
    assert [line["bundle_rental_cents"] for line in result["lines"]] == [8999, 17998]

    first = insert_asset(store, "CCC-1", depot_id, category_id, daily_rate_cents=5000)
    second = insert_asset(store, "DDD-1", depot_id, category_id, daily_rate_cents=5000)
    _kit(store, "KIT-EQUAL", [second, first])
    tied = kit_pricing.kit_price_preview(
        store, "KIT-EQUAL", START, START + timedelta(days=1), bundle_daily_rate_cents=9999
    )
    assert [line["bundle_rental_cents"] for line in tied["lines"]] == [5000, 4999]
    assert sum(line["bundle_rental_cents"] for line in tied["lines"]) == 9999


def test_pricing_rule_and_grace_apply_to_both_sides(store: Store) -> None:
    seed_fleet(store, kits=True)
    friday = START + timedelta(days=4)
    rule = pricing.PricingRule(weekend_uplift_percent=25, customer_discount_percent=10)
    result = kit_pricing.kit_price_preview(
        store,
        "KIT-A",
        friday,
        friday + timedelta(days=3),
        bundle_percent=15,
        pricing_rule=rule,
    )
    assert result["days"] == 3
    assert result["components"]["base_cents"] == 42000
    assert result["components"]["weekend_uplift_cents"] == 7000
    assert result["components"]["discount_cents"] == 4900
    assert result["components"]["rental_cents"] == 44100
    assert result["bundle_side"]["base_cents"] == 35700
    assert result["bundle_side"]["weekend_uplift_cents"] == 5950
    assert result["bundle_side"]["discount_cents"] == 4165
    assert result["bundle_side"]["rental_cents"] == 37485
    assert result["saving_cents"] == 6615
    assert result["components"]["deposit_cents"] == result["bundle_side"]["deposit_cents"]

    grace = kit_pricing.kit_price_preview(
        store, "KIT-A", START, START + timedelta(hours=26), bundle_percent=15
    )
    assert grace["days"] == 1
    past_grace = kit_pricing.kit_price_preview(
        store, "KIT-A", START, START + timedelta(hours=26, seconds=1), bundle_percent=15
    )
    assert past_grace["days"] == 2
    assert past_grace["components"]["rental_cents"] == 28000


def test_completeness_window_blockers_half_open_and_drafts(store: Store) -> None:
    seed_fleet(store, kits=True)
    ends = START + timedelta(days=2)
    # Touching the window and drafts hold nothing.
    _reservation(store, 1, 1, START - timedelta(days=1), START)
    _reservation(store, 2, 3, START, ends, status="draft")
    assert kit_pricing.kit_price_preview(store, "KIT-A", START, ends, bundle_percent=10)["complete"]

    _reservation(store, 3, 1, START + timedelta(days=1), ends + timedelta(days=1))
    insert_maintenance(store, 3, START - timedelta(days=1), START + timedelta(hours=1), "scheduled")
    result = kit_pricing.kit_price_preview(store, "KIT-A", START, ends, bundle_percent=10)
    assert result["complete"] is False
    assert result["missing"] == ["DRILL-1", "GEN-1"]
    assert result["available_count"] == 0
    blockers = {line["asset_code"]: line["blocker"] for line in result["lines"]}
    assert blockers["GEN-1"]["kind"] == "booking"
    assert blockers["GEN-1"]["id"] == 3
    assert blockers["DRILL-1"]["kind"] == "maintenance"
    # Pricing is still exact while incomplete.
    assert result["components"]["rental_cents"] == 28000
    assert result["bundle_side"]["rental_cents"] == 25200


def test_completeness_status_rental_out_and_transfer(store: Store) -> None:
    seed_fleet(store, kits=True)
    ends = START + timedelta(days=2)
    set_asset_status(store, "DRILL-1", "retired")
    _reservation(
        store, 1, 1, START - timedelta(days=3), START - timedelta(days=1), status="fulfilled"
    )
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, status, "
            "created_at) VALUES (1, 1, ?, ?, 'out', ?)",
            (stamp(START - timedelta(days=3)), stamp(START - timedelta(days=1)), CREATED),
        )
    result = kit_pricing.kit_price_preview(store, "KIT-A", START, ends, bundle_percent=10)
    assert result["complete"] is False
    blockers = {line["asset_code"]: line["blocker"] for line in result["lines"]}
    assert blockers["DRILL-1"] == {
        "kind": "status",
        "id": None,
        "status": "retired",
        "starts_at": None,
        "ends_at": None,
    }
    # Overdue and still out: no return is assumed before the window.
    assert blockers["GEN-1"]["kind"] == "rental_out"
    assert blockers["GEN-1"]["id"] == 1

    seed_store_transfer = kit_pricing.kit_price_preview(
        store, "KIT-B", START, ends, bundle_percent=10
    )
    assert seed_store_transfer["missing"] == ["DRILL-1"]
    insert_transfer(store, 2, START + timedelta(days=1), ends, "planned")
    moved = kit_pricing.kit_price_preview(store, "KIT-B", START, ends, bundle_percent=10)
    assert moved["missing"] == ["DRILL-1", "GEN-2"]
    gen2 = next(line for line in moved["lines"] if line["asset_code"] == "GEN-2")
    assert gen2["blocker"]["kind"] == "transfer"


def test_empty_and_zero_rate_kits(store: Store) -> None:
    seed_fleet(store, kits=True)
    empty = kit_pricing.kit_price_preview(
        store, "KIT-EMPTY", START, START + timedelta(days=2), bundle_percent=10
    )
    assert empty["complete"] is False
    assert empty["component_count"] == 0
    assert empty["components"]["rental_cents"] == 0
    assert empty["bundle_side"]["rental_cents"] == 0
    assert empty["saving_cents"] == 0
    assert empty["saving_percent"] is None
    fixed_empty = kit_pricing.kit_price_preview(
        store, "KIT-EMPTY", START, START + timedelta(days=2), bundle_daily_rate_cents=5000
    )
    assert fixed_empty["bundle_side"]["rental_cents"] == 10000
    assert fixed_empty["saving_cents"] == -10000
    assert fixed_empty["saving_percent"] is None

    depot_id, category_id = ensure_depot_category(store, "DEP-9", "CAT-9")
    free_a = insert_asset(store, "FREE-A", depot_id, category_id, daily_rate_cents=0)
    free_b = insert_asset(store, "FREE-B", depot_id, category_id, daily_rate_cents=0)
    _kit(store, "KIT-FREE", [free_a, free_b])
    free = kit_pricing.kit_price_preview(
        store, "KIT-FREE", START, START + timedelta(days=1), bundle_daily_rate_cents=9999
    )
    assert free["complete"] is True
    assert [line["bundle_rental_cents"] for line in free["lines"]] == [5000, 4999]
    assert free["saving_percent"] is None


def test_compare_kit_bundles_ranked_with_totals(store: Store) -> None:
    seed_fleet(store, kits=True)
    result = kit_pricing.compare_kit_bundles(
        store, ["KIT-A", "KIT-B"], START, START + timedelta(days=2), bundle_percent=10
    )
    assert result["kit_count"] == 2
    assert result["complete_count"] == 2
    assert [preview["kit_code"] for preview in result["previews"]] == ["KIT-B", "KIT-A"]
    assert result["component_rental_cents"] == 66000
    assert result["bundle_rental_cents"] == 59400
    assert result["saving_cents"] == 6600

    empty = kit_pricing.compare_kit_bundles(
        store, [], START, START + timedelta(days=2), bundle_percent=10
    )
    assert empty["kit_count"] == 0
    assert empty["starts_at"] == "2026-02-02T09:00:00Z"
    with raises_code(ValidationError, "duplicate_kit"):
        kit_pricing.compare_kit_bundles(
            store, ["KIT-A", "KIT-A"], START, START + timedelta(days=1), bundle_percent=10
        )
    with raises_code(ValidationError, "bad_code"):
        kit_pricing.compare_kit_bundles(
            store, "KIT-A", START, START + timedelta(days=1), bundle_percent=10
        )
    with raises_code(NotFoundError, "kit_not_found"):
        kit_pricing.compare_kit_bundles(
            store, ["KIT-A", "NOPE"], START, START + timedelta(days=1), bundle_percent=10
        )


def test_rows_flatten_and_foreign_refusal(store: Store) -> None:
    seed_fleet(store, kits=True)
    set_asset_status(store, "DRILL-1", "maintenance")
    preview = kit_pricing.kit_price_preview(
        store, "KIT-A", START, START + timedelta(days=1), bundle_percent=10
    )
    assert kit_pricing.kit_price_rows(preview) == [
        {
            "kit_code": "KIT-A",
            "asset_code": "DRILL-1",
            "category_code": "POWER",
            "depot_code": "SOUTH",
            "status": "maintenance",
            "available": False,
            "blocker_kind": "status",
            "daily_rate_cents": 4000,
            "deposit_cents": 20000,
            "component_rental_cents": 4000,
            "bundle_rental_cents": 3600,
            "saving_cents": 400,
        },
        {
            "kit_code": "KIT-A",
            "asset_code": "GEN-1",
            "category_code": "POWER",
            "depot_code": "NORTH",
            "status": "available",
            "available": True,
            "blocker_kind": None,
            "daily_rate_cents": 10000,
            "deposit_cents": 50000,
            "component_rental_cents": 10000,
            "bundle_rental_cents": 9000,
            "saving_cents": 1000,
        },
    ]
    with raises_code(ValidationError, "bad_preview"):
        kit_pricing.kit_price_rows({"kit_code": "KIT-A"})
    with raises_code(ValidationError, "bad_preview"):
        kit_pricing.kit_price_rows({"kit_code": "KIT-A", "saving_cents": 0, "lines": [{}]})


def test_refusals_and_read_only(store: Store) -> None:
    seed_fleet(store, kits=True)
    ends = START + timedelta(days=1)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    kit_pricing.kit_price_preview(store, "KIT-A", START, ends, bundle_percent=10)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after

    with raises_code(NotFoundError, "kit_not_found"):
        kit_pricing.kit_price_preview(store, "NOPE", START, ends, bundle_percent=10)
    for kwargs in (
        {},
        {"bundle_percent": 10, "bundle_daily_rate_cents": 100},
        {"bundle_percent": 0},
        {"bundle_percent": 91},
        {"bundle_percent": True},
        {"bundle_percent": 10**5000},
        {"bundle_daily_rate_cents": -1},
        {"bundle_daily_rate_cents": True},
        {"bundle_daily_rate_cents": 10**5000},
    ):
        with raises_code(ValidationError, "bad_bundle_price"):
            kit_pricing.kit_price_preview(store, "KIT-A", START, ends, **kwargs)
    with raises_code(ValidationError, "bad_time"):
        kit_pricing.kit_price_preview(
            store, "KIT-A", START.replace(microsecond=1), ends, bundle_percent=10
        )
    with raises_code(ValidationError, "bad_time"):
        kit_pricing.kit_price_preview(
            store, "KIT-A", START.replace(tzinfo=None), ends, bundle_percent=10
        )
    with raises_code(ValidationError, "bad_window"):
        kit_pricing.kit_price_preview(store, "KIT-A", ends, START, bundle_percent=10)
    with raises_code(ValidationError, "bad_pricing_rule"):
        kit_pricing.kit_price_preview(
            store, "KIT-A", START, ends, bundle_percent=10, pricing_rule="cheap"
        )
