"""Depreciation schedules and fleet valuation, exact to the cent."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import insert_category, insert_depot
from kitward import depreciation
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

UTC = timezone.utc


def instant(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def make_asset(
    store: Store,
    code: str,
    *,
    cost_cents: int,
    created_at: str = "2026-01-01T00:00:00Z",
    depot_code: str = "NORTH",
    status: str = "available",
) -> None:
    depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_code,))
    depot_id = int(depot["id"]) if depot else insert_depot(store, depot_code)
    category = store.fetch_one("SELECT id FROM categories WHERE code = 'POWER'")
    category_id = int(category["id"]) if category else insert_category(store, "POWER")
    store.connection.execute(
        "INSERT INTO assets(code, name, category_id, depot_id, daily_rate_cents, "
        "deposit_cents, replacement_cents, status, created_at) "
        "VALUES (?, ?, ?, ?, 10000, 50000, ?, ?, ?)",
        (code, f"Asset {code}", category_id, depot_id, cost_cents, status, created_at),
    )


def amounts(result: dict[str, Any]) -> list[int]:
    return [int(period["amount_cents"]) for period in result["periods"]]


def test_straight_line_with_salvage_exact(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    result = depreciation.schedule(
        store, "GEN-1", "straight_line", 1, 10, as_of=instant("2026-04-01T00:00:00Z")
    )
    assert result["cost_cents"] == 120000
    assert result["salvage_cents"] == 12000
    assert result["depreciable_base_cents"] == 108000
    assert result["periods_total"] == 12
    assert amounts(result) == [9000] * 12
    # Jan, Feb and Mar have ended by 1 April; the rest have not.
    assert result["periods_elapsed"] == 3
    assert [period["elapsed"] for period in result["periods"]] == [True] * 3 + [False] * 9
    assert result["accumulated_cents"] == 27000
    assert result["book_value_cents"] == 93000
    assert result["fully_depreciated"] is False
    assert result["periods"][0] == {
        "period": 1,
        "starts_at": "2026-01-01T00:00:00Z",
        "ends_at": "2026-02-01T00:00:00Z",
        "amount_cents": 9000,
        "accumulated_cents": 9000,
        "book_value_cents": 111000,
        "elapsed": True,
    }
    assert result["periods"][-1]["book_value_cents"] == 12000


def test_straight_line_rounding_sums_to_base_exactly(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=100001)
    result = depreciation.schedule(
        store, "GEN-1", "straight_line", 1, 0, as_of=instant("2027-01-01T00:00:00Z")
    )
    # Cumulative rounding of 100001 over 12 periods: amounts differ by
    # at most one cent and the total is the base, not 12 * 8333.
    assert amounts(result) == [
        8333,
        8334,
        8333,
        8334,
        8333,
        8334,
        8333,
        8333,
        8334,
        8333,
        8334,
        8333,
    ]
    assert sum(amounts(result)) == 100001
    assert result["accumulated_cents"] == 100001
    assert result["book_value_cents"] == 0
    assert result["fully_depreciated"] is True


def test_declining_balance_switches_and_lands_on_zero(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    result = depreciation.schedule(
        store, "GEN-1", "declining_balance", 1, 0, as_of=instant("2026-07-01T00:00:00Z")
    )
    # Double-declining at 2/12 of opening book value, switching to
    # straight line over the remaining periods from period 7, so the
    # tail is level instead of a final-period spike.
    assert amounts(result) == [
        20000,
        16667,
        13889,
        11574,
        9645,
        8038,
        6698,
        6698,
        6698,
        6698,
        6698,
        6697,
    ]
    assert sum(amounts(result)) == 120000
    assert result["periods_elapsed"] == 6
    assert result["accumulated_cents"] == 79813
    assert result["book_value_cents"] == 40187
    assert result["periods"][-1]["book_value_cents"] == 0


def test_declining_balance_never_below_salvage(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    result = depreciation.schedule(
        store, "GEN-1", "declining_balance", 1, 25, as_of=instant("2026-09-01T00:00:00Z")
    )
    assert result["salvage_cents"] == 30000
    # Period 8 is capped at the remaining base; after that the asset
    # sits at salvage for the rest of the life.
    assert amounts(result) == [20000, 16667, 13889, 11574, 9645, 8038, 6698, 3489, 0, 0, 0, 0]
    assert sum(amounts(result)) == 90000
    assert result["periods_elapsed"] == 8
    assert result["accumulated_cents"] == 90000
    assert result["book_value_cents"] == 30000
    assert result["fully_depreciated"] is True
    assert all(period["book_value_cents"] >= 30000 for period in result["periods"])


def test_mid_period_and_boundary_as_of(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    mid = depreciation.book_value(
        store, "GEN-1", "straight_line", 1, 0, as_of=instant("2026-01-15T12:00:00Z")
    )
    # No proration: the first period has not ended, so nothing counts.
    assert mid["periods_elapsed"] == 0
    assert mid["accumulated_cents"] == 0
    assert mid["book_value_cents"] == 120000
    assert "periods" not in mid

    boundary = depreciation.book_value(
        store, "GEN-1", "straight_line", 1, 0, as_of=instant("2026-02-01T00:00:00Z")
    )
    # A period ending exactly at as_of has completed.
    assert boundary["periods_elapsed"] == 1
    assert boundary["accumulated_cents"] == 10000
    assert boundary["book_value_cents"] == 110000


def test_month_end_anchor_clamps_then_recovers(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000, created_at="2026-01-31T09:00:00Z")
    result = depreciation.schedule(
        store, "GEN-1", "straight_line", 1, 0, as_of=instant("2026-01-31T09:00:00Z")
    )
    ends = [period["ends_at"] for period in result["periods"][:4]]
    assert ends == [
        "2026-02-28T09:00:00Z",
        "2026-03-31T09:00:00Z",
        "2026-04-30T09:00:00Z",
        "2026-05-31T09:00:00Z",
    ]


def test_salvage_rounding_and_zero_cost(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=99999)
    result = depreciation.book_value(
        store, "GEN-1", "straight_line", 5, 10, as_of=instant("2026-01-01T00:00:00Z")
    )
    # 10% of 99999 is 9999.9, rounded half away from zero.
    assert result["salvage_cents"] == 10000
    assert result["depreciable_base_cents"] == 89999

    make_asset(store, "FREE-1", cost_cents=0)
    free = depreciation.schedule(
        store, "FREE-1", "declining_balance", 3, 10, as_of=instant("2026-06-01T00:00:00Z")
    )
    assert amounts(free) == [0] * 36
    assert free["book_value_cents"] == 0
    assert free["fully_depreciated"] is True


def test_fleet_valuation_totals_by_depot_and_status(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000, depot_code="NORTH")
    make_asset(
        store,
        "DRILL-1",
        cost_cents=60000,
        created_at="2026-02-01T00:00:00Z",
        depot_code="SOUTH",
        status="maintenance",
    )
    make_asset(
        store,
        "SAW-1",
        cost_cents=80000,
        created_at="2026-05-01T00:00:00Z",
        depot_code="SOUTH",
    )
    insert_depot(store, "EAST")
    result = depreciation.fleet_valuation(
        store, "straight_line", 1, 0, as_of=instant("2026-04-01T00:00:00Z")
    )
    # SAW-1 entered service after as_of: excluded, not valued at cost.
    assert [asset["asset_code"] for asset in result["assets"]] == ["DRILL-1", "GEN-1"]
    assert result["totals"] == {
        "asset_count": 2,
        "cost_cents": 180000,
        "accumulated_cents": 40000,
        "book_value_cents": 140000,
        "salvage_cents": 0,
        "fully_depreciated_count": 0,
        "excluded_not_in_service": 1,
    }
    assert result["by_depot"] == [
        {
            "depot_code": "EAST",
            "asset_count": 0,
            "cost_cents": 0,
            "accumulated_cents": 0,
            "book_value_cents": 0,
        },
        {
            "depot_code": "NORTH",
            "asset_count": 1,
            "cost_cents": 120000,
            "accumulated_cents": 30000,
            "book_value_cents": 90000,
        },
        {
            "depot_code": "SOUTH",
            "asset_count": 1,
            "cost_cents": 60000,
            "accumulated_cents": 10000,
            "book_value_cents": 50000,
        },
    ]
    assert result["by_status"] == [
        {
            "status": "available",
            "asset_count": 1,
            "cost_cents": 120000,
            "accumulated_cents": 30000,
            "book_value_cents": 90000,
        },
        {
            "status": "maintenance",
            "asset_count": 1,
            "cost_cents": 60000,
            "accumulated_cents": 10000,
            "book_value_cents": 50000,
        },
        {
            "status": "retired",
            "asset_count": 0,
            "cost_cents": 0,
            "accumulated_cents": 0,
            "book_value_cents": 0,
        },
        {
            "status": "lost",
            "asset_count": 0,
            "cost_cents": 0,
            "accumulated_cents": 0,
            "book_value_cents": 0,
        },
    ]
    for asset in result["assets"]:
        assert asset["book_value_cents"] == asset["cost_cents"] - asset["accumulated_cents"]


def test_fleet_valuation_empty_fleet(store: Store) -> None:
    result = depreciation.fleet_valuation(
        store, "declining_balance", 5, 10, as_of=instant("2026-04-01T00:00:00Z")
    )
    assert result["assets"] == []
    assert result["by_depot"] == []
    assert result["totals"]["asset_count"] == 0
    assert result["totals"]["book_value_cents"] == 0
    assert result["totals"]["excluded_not_in_service"] == 0


@pytest.mark.parametrize(
    ("method", "life_years", "salvage_percent", "code"),
    [
        ("sum_of_years", 5, 10, "bad_choice"),
        ("straight_line", 0, 10, "bad_int"),
        ("straight_line", 51, 10, "bad_int"),
        ("straight_line", True, 10, "bad_int"),
        ("straight_line", 5.0, 10, "bad_int"),
        ("straight_line", 5, -1, "bad_int"),
        ("straight_line", 5, 91, "bad_int"),
        ("straight_line", 5, False, "bad_int"),
    ],
)
def test_invalid_terms_refused(
    store: Store, method: Any, life_years: Any, salvage_percent: Any, code: str
) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    with pytest.raises(ValidationError) as caught:
        depreciation.schedule(store, "GEN-1", method, life_years, salvage_percent)
    assert caught.value.code == code
    assert caught.value.exit_status == 2


def test_unknown_asset_and_bad_as_of_refused(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    with pytest.raises(NotFoundError) as missing:
        depreciation.book_value(store, "NOPE-1", "straight_line", 5, 10)
    assert missing.value.code == "asset_not_found"

    with pytest.raises(ValidationError) as naive:
        depreciation.book_value(store, "GEN-1", "straight_line", 5, 10, as_of=datetime(2026, 4, 1))
    assert naive.value.code == "bad_time"

    with pytest.raises(ValidationError) as text:
        depreciation.book_value(store, "GEN-1", "straight_line", 5, 10, as_of="2026-04-01")  # type: ignore[arg-type]
    assert text.value.code == "bad_time"

    with pytest.raises(ValidationError) as early:
        depreciation.book_value(
            store, "GEN-1", "straight_line", 5, 10, as_of=instant("2025-12-31T23:59:59Z")
        )
    assert early.value.code == "bad_time"
