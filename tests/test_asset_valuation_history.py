"""Fleet valuation series, exact to the cent at every sample point."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from kitward import asset_valuation_history, depreciation
from kitward.errors import ValidationError
from kitward.store import Store
from test_depreciation import instant, make_asset

UTC = timezone.utc


def series(store: Store, **overrides: Any) -> dict[str, Any]:
    terms: dict[str, Any] = {
        "method": "straight_line",
        "life_years": 1,
        "salvage_percent": 0,
        "starts": instant("2026-01-01T00:00:00Z"),
        "ends": instant("2026-04-01T00:00:00Z"),
        "step_days": 30,
    }
    terms.update(overrides)
    return asset_valuation_history.valuation_series(store, **terms)


def seed_fleet(store: Store) -> None:
    make_asset(store, "GEN-1", cost_cents=120000)
    make_asset(store, "DRILL-1", cost_cents=60000, created_at="2026-02-01T00:00:00Z")


def test_series_points_and_deltas_exact(store: Store) -> None:
    seed_fleet(store)
    result = series(store)
    # Straight line over 12 months: GEN-1 loses 10000 a month from
    # 1 Jan, DRILL-1 loses 5000 a month from 1 Feb and joins the
    # fleet at the first sample on/after its in-service instant.
    assert [point["as_of"] for point in result["points"]] == [
        "2026-01-01T00:00:00Z",
        "2026-01-31T00:00:00Z",
        "2026-03-02T00:00:00Z",
        "2026-04-01T00:00:00Z",
    ]
    assert [point["book_value_cents"] for point in result["points"]] == [
        120000,
        120000,
        155000,
        140000,
    ]
    assert [point["accumulated_cents"] for point in result["points"]] == [0, 0, 25000, 40000]
    assert [point["asset_count"] for point in result["points"]] == [1, 1, 2, 2]
    assert [point["excluded_not_in_service"] for point in result["points"]] == [1, 1, 0, 0]
    assert [point["delta_book_value_cents"] for point in result["points"]] == [
        None,
        0,
        35000,
        -15000,
    ]
    assert result["points"][2]["delta_cost_cents"] == 60000
    assert result["points"][2]["delta_accumulated_cents"] == 25000
    assert result["summary"] == {
        "point_count": 4,
        "opening_book_value_cents": 120000,
        "closing_book_value_cents": 140000,
        "book_delta_cents": 20000,
        "book_change_percent": 16.67,
        "cost_delta_cents": 60000,
        "accumulated_delta_cents": 40000,
        "asset_count_delta": 1,
        "lowest_book_value_cents": 120000,
        "lowest_at": "2026-01-01T00:00:00Z",
        "highest_book_value_cents": 155000,
        "highest_at": "2026-03-02T00:00:00Z",
    }
    # The identity the summary promises, in exact cents.
    summary = result["summary"]
    assert summary["book_delta_cents"] == (
        summary["cost_delta_cents"] - summary["accumulated_delta_cents"]
    )


def test_points_agree_with_fleet_valuation(store: Store) -> None:
    seed_fleet(store)
    result = series(
        store,
        method="declining_balance",
        life_years=5,
        salvage_percent=10,
        ends=instant("2026-07-01T00:00:00Z"),
        step_days=45,
    )
    for point in result["points"]:
        totals = depreciation.fleet_valuation(
            store,
            "declining_balance",
            5,
            10,
            as_of=instant(point["as_of"]),
        )["totals"]
        assert point["book_value_cents"] == totals["book_value_cents"]
        assert point["accumulated_cents"] == totals["accumulated_cents"]
        assert point["cost_cents"] == totals["cost_cents"]
        assert point["salvage_cents"] == totals["salvage_cents"]


def test_final_point_is_ends_even_off_step(store: Store) -> None:
    seed_fleet(store)
    result = series(store, ends=instant("2026-04-15T00:00:00Z"), step_days=90)
    assert [point["as_of"] for point in result["points"]] == [
        "2026-01-01T00:00:00Z",
        "2026-04-01T00:00:00Z",
        "2026-04-15T00:00:00Z",
    ]
    # No monthly period ends between 1 and 15 April for either asset,
    # so the appended point repeats the 1 April book value exactly.
    assert result["points"][-1]["book_value_cents"] == 140000
    assert result["points"][-1]["delta_book_value_cents"] == 0


def test_empty_fleet_zeroes_and_no_percent(store: Store) -> None:
    result = series(store)
    assert all(point["book_value_cents"] == 0 for point in result["points"])
    assert result["summary"]["book_delta_cents"] == 0
    assert result["summary"]["book_change_percent"] is None
    assert result["summary"]["lowest_at"] == "2026-01-01T00:00:00Z"


def test_iso_text_and_offset_inputs(store: Store) -> None:
    seed_fleet(store)
    by_text = series(store, starts="2026-01-01T02:00:00+02:00", ends="2026-04-01T00:00:00Z")
    assert by_text["starts_at"] == "2026-01-01T00:00:00Z"
    assert by_text["summary"] == series(store)["summary"]


def test_series_is_read_only(store: Store) -> None:
    seed_fleet(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    series(store)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None
    assert after["n"] == before["n"]


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"step_days": 0}, "bad_int"),
        ({"step_days": True}, "bad_int"),
        ({"step_days": 3651}, "bad_int"),
        ({"method": "sum_of_years"}, "bad_choice"),
        ({"life_years": 0}, "bad_int"),
        ({"salvage_percent": 91}, "bad_int"),
        ({"starts": instant("2026-04-01T00:00:00Z")}, "bad_window"),
        ({"ends": instant("2026-01-01T00:00:00Z")}, "bad_window"),
        ({"starts": datetime(2026, 1, 1)}, "bad_time"),
        ({"starts": "2026-01-01"}, "bad_time"),
        ({"ends": instant("2026-04-01T00:00:00Z").replace(microsecond=500000)}, "bad_time"),
        (
            {"ends": instant("2029-01-01T00:00:00Z"), "step_days": 1},
            "bad_window",
        ),
    ],
)
def test_invalid_series_refused(store: Store, overrides: dict[str, Any], code: str) -> None:
    seed_fleet(store)
    with pytest.raises(ValidationError) as caught:
        series(store, **overrides)
    assert caught.value.code == code
    assert caught.value.exit_status == 2
