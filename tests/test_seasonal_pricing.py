"""Seasonal pricing: exact seasonal-vs-standard previews, no table."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest

from conftest import at, raises_code, seed_fleet, set_asset_status
from kitward import seasonal_pricing
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.store import Store

PEAK = {
    "seasons": [
        {
            "name": "peak",
            "starts_on": "2026-02-03",
            "ends_on": "2026-02-05",
            "percent": 25,
        }
    ]
}


@pytest.fixture()
def fleet(store: Store) -> Store:
    seed_fleet(store)
    return store


def preview(
    store: Store,
    calendar: dict[str, Any],
    *,
    customer: str = "CUST-1",
    assets: list[str] | None = None,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
) -> dict[str, Any]:
    return seasonal_pricing.price_preview(
        store,
        customer,
        assets if assets is not None else ["GEN-1", "DRILL-1"],
        starts_at if starts_at is not None else at(),
        ends_at if ends_at is not None else at(days=4),
        calendar,
    )


# -- exact pricing -----------------------------------------------------------


def test_peak_season_preview_exact(fleet: Store) -> None:
    # Four billable days from Mon 2026-02-02 09:00 UTC; peak covers the
    # block-start dates 3 and 4 February, not 2 or 5 February.
    result = preview(fleet, PEAK)
    assert result["customer_code"] == "CUST-1"
    assert result["customer_blocked"] is False
    assert result["starts_at"] == "2026-02-02T09:00:00Z"
    assert result["ends_at"] == "2026-02-06T09:00:00Z"
    assert result["days"] == 4
    assert result["season_days"] == 2
    assert result["standard_days"] == 2
    assert result["day_breakdown"] == [
        {"date": "2026-02-02", "season": None, "percent": None},
        {"date": "2026-02-03", "season": "peak", "percent": 25},
        {"date": "2026-02-04", "season": "peak", "percent": 25},
        {"date": "2026-02-05", "season": None, "percent": None},
    ]
    # Lines come back sorted by asset code.
    assert result["lines"] == [
        {
            "asset_code": "DRILL-1",
            "standard_daily_rate_cents": 4000,
            "season_days": 2,
            "standard_days": 2,
            "standard_cents": 16000,
            "seasonal_cents": 18000,  # 4000 + 5000 + 5000 + 4000
            "difference_cents": 2000,
        },
        {
            "asset_code": "GEN-1",
            "standard_daily_rate_cents": 10000,
            "season_days": 2,
            "standard_days": 2,
            "standard_cents": 40000,
            "seasonal_cents": 45000,  # 10000 + 12500 + 12500 + 10000
            "difference_cents": 5000,
        },
    ]
    assert result["standard_rental_cents"] == 56000
    assert result["seasonal_rental_cents"] == 63000
    assert result["difference_cents"] == 7000
    assert result["deposit_cents"] == 70000
    assert result["standard_upfront_cents"] == 126000
    assert result["seasonal_upfront_cents"] == 133000


def test_discount_season_rounds_per_asset_per_day(fleet: Store) -> None:
    with fleet.transaction() as conn:
        conn.execute("UPDATE assets SET daily_rate_cents = 9999 WHERE code = 'GEN-1'")
    calendar = {
        "seasons": [
            {
                "name": "winter",
                "starts_on": "2026-02-01",
                "ends_on": "2026-03-01",
                "percent": -20,
            }
        ]
    }
    result = preview(fleet, calendar, assets=["GEN-1"], ends_at=at(days=3))
    # 20% of 9999 is 1999.8, rounded half away from zero to 2000 a day,
    # so each day prices at 7999 and three days at 23997.
    assert result["lines"][0]["seasonal_cents"] == 23997
    assert result["lines"][0]["standard_cents"] == 29997
    assert result["difference_cents"] == -6000
    assert result["season_days"] == 3
    assert result["standard_days"] == 0


def test_empty_calendar_prices_standard(fleet: Store) -> None:
    for calendar in ({}, {"seasons": []}):
        result = preview(fleet, calendar)
        assert result["seasonal_rental_cents"] == result["standard_rental_cents"] == 56000
        assert result["difference_cents"] == 0
        assert result["season_days"] == 0


def test_grace_day_judged_by_block_start_date(fleet: Store) -> None:
    # 26 hours bills one day starting 2 February, even though the hire
    # runs into 3 February when peak begins.
    result = preview(fleet, PEAK, assets=["GEN-1"], ends_at=at(hours=26))
    assert result["days"] == 1
    assert result["day_breakdown"] == [{"date": "2026-02-02", "season": None, "percent": None}]
    assert result["seasonal_rental_cents"] == 10000
    # One second past the grace bills a second day, starting 3 February.
    result = preview(fleet, PEAK, assets=["GEN-1"], ends_at=at(hours=26, seconds=1))
    assert result["days"] == 2
    assert result["seasonal_rental_cents"] == 10000 + 12500


def test_block_start_date_is_utc_not_local(fleet: Store) -> None:
    # 2026-02-03 01:00 at +05:00 is 2026-02-02 20:00 UTC, so the first
    # billable day is a standard 2 February day.
    starts = datetime(2026, 2, 3, 1, 0, tzinfo=timezone(timedelta(hours=5)))
    result = preview(
        fleet, PEAK, assets=["GEN-1"], starts_at=starts, ends_at=starts + timedelta(days=1)
    )
    assert result["day_breakdown"] == [{"date": "2026-02-02", "season": None, "percent": None}]
    assert result["seasonal_rental_cents"] == 10000


def test_touching_seasons_price_their_own_days(fleet: Store) -> None:
    calendar = {
        "seasons": [
            {"name": "early", "starts_on": "2026-02-02", "ends_on": "2026-02-04", "percent": 10},
            {"name": "late", "starts_on": "2026-02-04", "ends_on": "2026-02-06", "percent": -10},
        ]
    }
    result = preview(fleet, calendar, assets=["GEN-1"])
    # 11000 + 11000 + 9000 + 9000 against 40000 standard.
    assert result["seasonal_rental_cents"] == 40000
    assert result["difference_cents"] == 0
    assert [day["season"] for day in result["day_breakdown"]] == [
        "early",
        "early",
        "late",
        "late",
    ]


def test_preview_writes_nothing(fleet: Store) -> None:
    before = fleet.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    preview(fleet, PEAK)
    after = fleet.fetch_one(
        "SELECT (SELECT COUNT(*) FROM audit_log) AS audit, "
        "(SELECT COUNT(*) FROM reservations) AS reservations"
    )
    assert before == after


def test_blocked_customer_previewed_and_flagged(fleet: Store) -> None:
    result = preview(fleet, PEAK, customer="CUST-BAD", assets=["GEN-1"])
    assert result["customer_blocked"] is True
    assert result["seasonal_rental_cents"] == 45000


# -- calendar validation -----------------------------------------------------


def test_validate_normalises_and_sorts() -> None:
    calendar = {
        "seasons": [
            {
                "name": " peak ",
                "starts_on": date(2026, 6, 1),
                "ends_on": "2026-09-01",
                "percent": 25,
            },
            {"name": "winter", "starts_on": "2026-01-01", "ends_on": "2026-02-01", "percent": -20},
        ]
    }
    assert seasonal_pricing.validate_seasonal_calendar(calendar) == {
        "seasons": [
            {
                "name": "winter",
                "starts_on": "2026-01-01",
                "ends_on": "2026-02-01",
                "percent": -20,
                "days": 31,
            },
            {
                "name": "peak",
                "starts_on": "2026-06-01",
                "ends_on": "2026-09-01",
                "percent": 25,
                "days": 92,
            },
        ],
        "season_count": 2,
    }
    assert seasonal_pricing.validate_seasonal_calendar({}) == {"seasons": [], "season_count": 0}


def test_season_on_boundaries() -> None:
    assert seasonal_pricing.season_on(PEAK, "2026-02-02") is None
    season = seasonal_pricing.season_on(PEAK, date(2026, 2, 3))
    assert season is not None and season["name"] == "peak"
    assert seasonal_pricing.season_on(PEAK, "2026-02-05") is None


@pytest.mark.parametrize(
    "seasons",
    [
        # Overlapping ranges, in either list order.
        [
            {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
            {"name": "b", "starts_on": "2026-02-09", "ends_on": "2026-02-20", "percent": 20},
        ],
        [
            {"name": "b", "starts_on": "2026-02-09", "ends_on": "2026-02-20", "percent": 20},
            {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
        ],
        # One season nested inside another.
        [
            {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-03-01", "percent": 10},
            {"name": "b", "starts_on": "2026-02-10", "ends_on": "2026-02-12", "percent": 20},
        ],
        # Identical ranges under two names.
        [
            {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10},
            {"name": "b", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": -10},
        ],
    ],
)
def test_overlapping_seasons_refused(seasons: list[dict[str, Any]]) -> None:
    with raises_code(ValidationError, "seasonal_overlap"):
        seasonal_pricing.validate_seasonal_calendar({"seasons": seasons})


@pytest.mark.parametrize(
    ("calendar", "code"),
    [
        ("peak", "bad_seasonal_calendar"),
        ({"season": []}, "unknown_field"),
        ({"seasons": "peak"}, "bad_seasonal_calendar"),
        ({"seasons": ["peak"]}, "bad_seasonal_calendar"),
        (
            {"seasons": [{"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10"}]},
            "bad_seasonal_calendar",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": 10,
                        "categories": ["POWER"],
                    }
                ]
            },
            "unknown_field",
        ),
        (
            {
                "seasons": [
                    {"name": " ", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 10}
                ]
            },
            "blank",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": 10,
                    },
                    {
                        "name": "a",
                        "starts_on": "2026-03-01",
                        "ends_on": "2026-03-10",
                        "percent": 10,
                    },
                ]
            },
            "bad_seasonal_calendar",
        ),
        (
            {
                "seasons": [
                    {"name": "a", "starts_on": "2026-02-10", "ends_on": "2026-02-10", "percent": 10}
                ]
            },
            "bad_seasonal_calendar",
        ),
        (
            {
                "seasons": [
                    {"name": "a", "starts_on": "2026-02-10", "ends_on": "2026-02-01", "percent": 10}
                ]
            },
            "bad_seasonal_calendar",
        ),
        (
            {
                "seasons": [
                    {"name": "a", "starts_on": "01/02/2026", "ends_on": "2026-02-10", "percent": 10}
                ]
            },
            "bad_date",
        ),
        (
            {
                "seasons": [
                    {"name": "a", "starts_on": "2026-02-30", "ends_on": "2026-03-10", "percent": 10}
                ]
            },
            "bad_date",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": datetime(2026, 2, 1, tzinfo=timezone.utc),
                        "ends_on": "2026-02-10",
                        "percent": 10,
                    }
                ]
            },
            "bad_date",
        ),
        (
            {
                "seasons": [
                    {"name": "a", "starts_on": "2026-02-01", "ends_on": "2026-02-10", "percent": 0}
                ]
            },
            "bad_seasonal_calendar",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": -91,
                    }
                ]
            },
            "bad_int",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": 201,
                    }
                ]
            },
            "bad_int",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": True,
                    }
                ]
            },
            "bad_int",
        ),
        (
            {
                "seasons": [
                    {
                        "name": "a",
                        "starts_on": "2026-02-01",
                        "ends_on": "2026-02-10",
                        "percent": 12.5,
                    }
                ]
            },
            "bad_int",
        ),
    ],
)
def test_bad_calendars_refused(calendar: Any, code: str) -> None:
    with raises_code(ValidationError, code):
        seasonal_pricing.validate_seasonal_calendar(calendar)


def test_percent_bounds_accepted() -> None:
    calendar = {
        "seasons": [
            {"name": "deep", "starts_on": "2026-02-01", "ends_on": "2026-02-02", "percent": -90},
            {"name": "surge", "starts_on": "2026-02-02", "ends_on": "2026-02-03", "percent": 200},
        ]
    }
    assert seasonal_pricing.validate_seasonal_calendar(calendar)["season_count"] == 2


# -- selection refusals ------------------------------------------------------


def test_unknown_customer_and_asset_refused(fleet: Store) -> None:
    with raises_code(NotFoundError, "not_found"):
        preview(fleet, PEAK, customer="NOPE")
    with raises_code(NotFoundError, "not_found"):
        preview(fleet, PEAK, assets=["GEN-1", "NOPE"])


def test_retired_asset_refused(fleet: Store) -> None:
    set_asset_status(fleet, "GEN-1", "retired")
    with raises_code(StateError, "asset_unavailable"):
        preview(fleet, PEAK, assets=["GEN-1"])


def test_duplicate_and_empty_selection_refused(fleet: Store) -> None:
    with raises_code(ValidationError, "duplicate_asset"):
        preview(fleet, PEAK, assets=["GEN-1", "GEN-1"])
    with raises_code(ValidationError, "empty_selection"):
        preview(fleet, PEAK, assets=[])
    with raises_code(ValidationError, "bad_code"):
        seasonal_pricing.price_preview(fleet, "CUST-1", "GEN-1", at(), at(days=1), PEAK)  # type: ignore[arg-type]
