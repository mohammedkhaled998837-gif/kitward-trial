"""Customer profitability trend: exact months, slope and direction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import insert_customer, raises_code
from kitward import customer_profitability, customer_profitability_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
CREATED = "2025-12-01T00:00:00Z"


def _rental(store: Store, customer_id: int, charges: list[tuple[str, int, str]]) -> None:
    """One rental carrying charges billed across several months."""
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, '2026-01-02T09:00:00Z', "
        "'2026-01-09T09:00:00Z', 'fulfilled', 0, ?)",
        (customer_id, CREATED),
    )
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-01-02T09:00:00Z', "
        "'2026-01-09T09:00:00Z', '2026-01-09T09:00:00Z', 'returned', ?)",
        (reservation_id, CREATED),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, amount, created_at in charges:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            (rental_id, kind, amount, created_at),
        )


def _monthly(amounts: list[int]) -> list[tuple[str, int, str]]:
    return [
        ("rental", amount, f"2026-{month:02d}-05T09:00:00Z")
        for month, amount in enumerate(amounts, start=1)
        if amount
    ]


@pytest.fixture()
def world(store: Store) -> Store:
    alpha = insert_customer(store, "ALPHA")
    _rental(
        store,
        alpha,
        [
            *_monthly([10000, 20000, 30000, 40000]),
            ("damage", 5000, "2026-02-06T09:00:00Z"),
            ("damage", -5000, "2026-02-07T09:00:00Z"),
            ("rental", 999999, "2025-12-31T23:59:59Z"),  # before window
            ("rental", 888888, "2026-05-01T00:00:00Z"),  # window end excluded
        ],
    )
    beta = insert_customer(store, "BETA")
    _rental(store, beta, _monthly([40000, 30000, 20000, 10000]))
    gamma = insert_customer(store, "GAMMA")
    _rental(store, gamma, _monthly([20000, 20000, 20000, 20000]))
    delta = insert_customer(store, "DELTA")
    _rental(store, delta, _monthly([0, 0, 50000, 0]))
    insert_customer(store, "EPSILON")
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def test_directions_slope_and_momentum_exact(world: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report(world, START, END)
    assert [segment["month"] for segment in report["months"]] == [
        "2026-01",
        "2026-02",
        "2026-03",
        "2026-04",
    ]
    assert all(segment["complete"] for segment in report["months"])
    # Net tie at 100000: ALPHA ranks first on gross (damage billed).
    assert [(row["rank"], row["customer_code"]) for row in report["customers"]] == [
        (1, "ALPHA"),
        (2, "BETA"),
        (3, "GAMMA"),
        (4, "DELTA"),
        (5, "EPSILON"),
    ]
    rows = _by_code(report)

    alpha = rows["ALPHA"]
    assert [month["net_cents"] for month in alpha["months"]] == [10000, 20000, 30000, 40000]
    assert [month["cumulative_net_cents"] for month in alpha["months"]] == [
        10000,
        30000,
        60000,
        100000,
    ]
    assert [month["change_cents"] for month in alpha["months"]] == [None, 10000, 10000, 10000]
    assert [month["change_percent"] for month in alpha["months"]] == [None, 100.0, 50.0, 33.33]
    assert [month["share_of_fleet_net_percent"] for month in alpha["months"]] == [
        14.29,
        28.57,
        25.0,
        57.14,
    ]
    february = alpha["months"][1]
    assert february["gross_revenue_cents"] == 25000
    assert february["credits_cents"] == 5000
    assert february["core_cents"] == 20000
    assert february["friction_cents"] == 0
    assert february["credit_rate_percent"] == 20.0
    assert february["friction_share_percent"] == 0.0
    assert alpha["gross_revenue_cents"] == 105000
    assert alpha["credits_cents"] == 5000
    assert alpha["net_cents"] == 100000
    assert alpha["damage_cents"] == 0
    # One rental billed in four months is one rental, not four.
    assert alpha["rental_count"] == 1
    assert [month["rental_count"] for month in alpha["months"]] == [1, 1, 1, 1]
    assert alpha["active_month_count"] == 4
    assert alpha["first_active_month"] == "2026-01"
    assert alpha["last_active_month"] == "2026-04"
    assert alpha["mean_monthly_net_cents"] == 25000.0
    assert alpha["slope_cents_per_month"] == 10000.0
    assert alpha["intercept_cents"] == 10000.0
    assert alpha["direction"] == "improving"
    assert alpha["first_half_net_cents"] == 30000
    assert alpha["second_half_net_cents"] == 70000
    assert alpha["momentum_cents"] == 40000
    assert alpha["momentum_percent"] == 133.33
    assert alpha["volatility_cents"] == 11180.34
    assert alpha["coefficient_of_variation_percent"] == 44.72
    assert alpha["peak_month"] == "2026-04"
    assert alpha["peak_net_cents"] == 40000
    assert alpha["trough_month"] == "2026-01"
    assert alpha["trough_net_cents"] == 10000
    assert alpha["growth_streak_months"] == 3
    assert alpha["decline_streak_months"] == 0
    assert alpha["net_share_percent"] == 30.3
    assert alpha["credit_rate_percent"] == 4.76

    beta = rows["BETA"]
    assert beta["slope_cents_per_month"] == -10000.0
    assert beta["intercept_cents"] == 40000.0
    assert beta["direction"] == "declining"
    assert beta["momentum_cents"] == -40000
    assert beta["momentum_percent"] == -57.14
    assert beta["growth_streak_months"] == 0
    assert beta["decline_streak_months"] == 3
    assert beta["peak_month"] == "2026-01"
    assert beta["trough_month"] == "2026-04"

    gamma = rows["GAMMA"]
    assert gamma["slope_cents_per_month"] == 0.0
    assert gamma["direction"] == "stable"
    assert gamma["momentum_cents"] == 0
    assert gamma["momentum_percent"] == 0.0
    assert gamma["volatility_cents"] == 0.0
    assert gamma["coefficient_of_variation_percent"] == 0.0

    delta = rows["DELTA"]
    assert [month["net_cents"] for month in delta["months"]] == [0, 0, 50000, 0]
    assert delta["active_month_count"] == 1
    assert delta["slope_cents_per_month"] == 5000.0
    assert delta["intercept_cents"] == 5000.0
    # A steep fitted line from one active month is not a trend.
    assert delta["direction"] == "insufficient_data"
    assert delta["first_half_net_cents"] == 0
    assert delta["second_half_net_cents"] == 50000
    assert delta["momentum_cents"] == 50000
    assert delta["momentum_percent"] is None
    assert delta["peak_month"] == "2026-03"
    assert delta["trough_month"] == "2026-01"
    assert delta["trough_net_cents"] == 0

    epsilon = rows["EPSILON"]
    assert epsilon["net_cents"] == 0
    assert epsilon["direction"] == "insufficient_data"
    assert epsilon["peak_month"] is None
    assert epsilon["trough_month"] is None
    assert epsilon["coefficient_of_variation_percent"] is None
    assert epsilon["net_share_percent"] == 0.0


def test_fleet_months_and_totals_reconcile(world: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report(world, START, END)
    fleet = report["fleet_months"]
    assert [month["net_cents"] for month in fleet] == [70000, 70000, 120000, 70000]
    assert [month["cumulative_net_cents"] for month in fleet] == [
        70000,
        140000,
        260000,
        330000,
    ]
    assert [month["change_cents"] for month in fleet] == [None, 0, 50000, -50000]
    assert [month["change_percent"] for month in fleet] == [None, 0.0, 71.43, -41.67]
    assert [month["active_customer_count"] for month in fleet] == [3, 3, 4, 3]

    totals = report["totals"]
    assert totals["customer_count"] == 5
    assert totals["active_customer_count"] == 4
    assert totals["month_count"] == 4
    assert totals["rental_count"] == 4
    assert totals["charge_count"] == 15
    assert totals["gross_revenue_cents"] == 335000
    assert totals["credits_cents"] == 5000
    assert totals["net_cents"] == 330000
    assert totals["core_cents"] == 330000
    assert totals["friction_cents"] == 0
    assert totals["direction_counts"] == {
        "improving": 1,
        "stable": 1,
        "declining": 1,
        "insufficient_data": 2,
    }
    # Monthly nets sum to the window profitability report, per customer.
    window = customer_profitability.customer_profitability(world, START, END)
    window_rows = _by_code(window)
    for row in report["customers"]:
        assert sum(month["net_cents"] for month in row["months"]) == row["net_cents"]
        assert row["net_cents"] == window_rows[row["customer_code"]]["net_cents"]
        assert (
            row["gross_revenue_cents"] == window_rows[row["customer_code"]]["gross_revenue_cents"]
        )
    assert totals["net_cents"] == window["totals"]["net_cents"]


def test_partial_months_are_flagged_not_scaled(world: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report(
        world,
        datetime(2026, 2, 15, tzinfo=timezone.utc),
        datetime(2026, 4, 15, tzinfo=timezone.utc),
    )
    assert report["months"] == [
        {
            "month": "2026-02",
            "starts_at": "2026-02-15T00:00:00Z",
            "ends_at": "2026-03-01T00:00:00Z",
            "complete": False,
        },
        {
            "month": "2026-03",
            "starts_at": "2026-03-01T00:00:00Z",
            "ends_at": "2026-04-01T00:00:00Z",
            "complete": True,
        },
        {
            "month": "2026-04",
            "starts_at": "2026-04-01T00:00:00Z",
            "ends_at": "2026-04-15T00:00:00Z",
            "complete": False,
        },
    ]
    # Only the March and April charges fall inside the window.
    assert report["totals"]["net_cents"] == 190000
    alpha = _by_code(report)["ALPHA"]
    assert [month["net_cents"] for month in alpha["months"]] == [0, 30000, 40000]
    assert [month["complete"] for month in alpha["months"]] == [False, True, False]


def test_filter_limit_single_and_rows(world: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report(
        world, START, END, customer_code="BETA"
    )
    assert [row["customer_code"] for row in report["customers"]] == ["BETA"]
    assert report["customers"][0]["rank"] == 2
    assert report["totals"]["net_cents"] == 330000
    assert report["fleet_months"][0]["net_cents"] == 70000

    limited = customer_profitability_trend.profitability_trend_report(world, START, END, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["customer_count"] == 2
    assert limited["truncated"] is True
    assert limited["totals"]["customer_count"] == 5

    single = customer_profitability_trend.customer_profitability_trend(world, "GAMMA", START, END)
    assert single["customer"]["customer_code"] == "GAMMA"
    assert single["customer"]["rank"] == 3
    assert single["customer"]["direction"] == "stable"
    assert single["totals"]["net_cents"] == 330000

    rows = customer_profitability_trend.profitability_trend_rows(report)
    assert len(rows) == 4
    assert rows[0]["customer_code"] == "BETA"
    assert rows[0]["rank"] == 2
    assert rows[0]["direction"] == "declining"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cents"] == 40000
    with raises_code(ValidationError, "bad_report"):
        customer_profitability_trend.profitability_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_profitability_trend.profitability_trend_rows(
            {"customers": [{"customer_code": "ALPHA", "months": [{"month": "2026-01"}]}]}
        )
    with raises_code(NotFoundError, "customer_not_found"):
        customer_profitability_trend.profitability_trend_report(
            world, START, END, customer_code="NOPE-1"
        )


def test_offset_text_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = customer_profitability_trend.profitability_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00"
    )
    assert report["totals"]["net_cents"] == 330000
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store_and_single_month(store: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["net_cents"] == 0
    assert [month["net_cents"] for month in report["fleet_months"]] == [0, 0, 0, 0]

    customer = insert_customer(store, "SOLO")
    _rental(store, customer, [("rental", 12000, "2026-01-05T09:00:00Z")])
    single = customer_profitability_trend.profitability_trend_report(
        store, START, datetime(2026, 2, 1, tzinfo=timezone.utc)
    )
    solo = single["customers"][0]
    assert solo["slope_cents_per_month"] is None
    assert solo["intercept_cents"] is None
    assert solo["direction"] == "insufficient_data"
    assert solo["first_half_net_cents"] is None
    assert solo["second_half_net_cents"] == 12000
    assert solo["momentum_cents"] is None
    assert solo["momentum_percent"] is None


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation(world: Store) -> None:
    report = customer_profitability_trend.profitability_trend_report
    with raises_code(ValidationError, "bad_window"):
        report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, datetime(2037, 1, 1, tzinfo=timezone.utc))
    with raises_code(ValidationError, "bad_time"):
        report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 1, 1, tzinfo=_Offsetless()), END)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=0)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=True)
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=10**5000)
    with raises_code(ValidationError, "bad_code"):
        report(world, START, END, customer_code="not a code")
