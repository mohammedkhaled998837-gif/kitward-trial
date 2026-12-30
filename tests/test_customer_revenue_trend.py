"""Customer revenue trend: exact rolling, yield and concentration."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest

from conftest import TREND_JUL_END as END
from conftest import TREND_START as START
from conftest import (
    assert_direction_counts,
    assert_month_fields,
    assert_trend_validation,
    insert_customer,
    raises_code,
    seed_customer_money_world,
)
from kitward import customer_revenue_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from trend_seeders import assert_trend_limited, assert_trend_single
from trend_seeders import customer_trend_rental as _rental

CREATED = "2025-12-01T00:00:00Z"


@pytest.fixture()
def world(store: Store) -> Store:
    return seed_customer_money_world(
        store,
        alpha=(10000, 20000, 30000, 40000, 50000, 60000),
        beta=(60000, 50000, 40000, 30000, 20000, 10000),
        gamma=(20000, 20000, 20000, 20000, 20000, 20000),
        delta=(0, 0, 50000, 0, 0, 0),
        excluded_end="2026-07-01T00:00:00Z",
        gamma_blocked=True,
    )


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def test_rolling_run_rate_and_quarter_change_exact(world: Store) -> None:
    report = customer_revenue_trend.revenue_trend_report(world, START, END)
    assert_month_fields(
        report["months"], month=["2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06"]
    )
    # Net tie at 210000: ALPHA ranks first on gross (damage billed).
    assert [(row["rank"], row["customer_code"]) for row in report["customers"]] == [
        (1, "ALPHA"),
        (2, "BETA"),
        (3, "GAMMA"),
        (4, "DELTA"),
        (5, "EPSILON"),
    ]
    rows = _by_code(report)

    alpha = rows["ALPHA"]
    assert_month_fields(alpha["months"], net_cents=[10000, 20000, 30000, 40000, 50000, 60000])
    assert_month_fields(
        alpha["months"], rolling_3m_net_cents=[None, None, 60000, 90000, 120000, 150000]
    )
    assert_month_fields(
        alpha["months"], rolling_3m_change_cents=[None, None, None, 30000, 30000, 30000]
    )
    assert alpha["months"][3]["rolling_3m_change_percent"] == 50.0
    assert alpha["months"][5]["rolling_3m_average_cents"] == 50000.0
    assert alpha["latest_rolling_3m_net_cents"] == 150000
    assert alpha["latest_rolling_3m_average_cents"] == 50000.0
    assert alpha["annualised_run_rate_cents"] == 600000
    assert alpha["prior_quarter_net_cents"] == 60000
    assert alpha["quarter_change_cents"] == 90000
    assert alpha["quarter_change_percent"] == 150.0
    assert alpha["direction"] == "improving"
    assert alpha["slope_cents_per_month"] == 10000.0
    assert alpha["gross_revenue_cents"] == 215000
    assert alpha["credits_cents"] == 5000
    assert alpha["net_cents"] == 210000
    assert alpha["credit_rate_percent"] == 2.33
    assert alpha["core_share_percent"] == 100.0
    assert alpha["gross_share_percent"] == 36.13
    assert alpha["first_half_share_percent"] == 18.75
    assert alpha["second_half_share_percent"] == 55.56
    assert alpha["share_change_points"] == 36.81
    assert alpha["reasons"] == []

    beta = rows["BETA"]
    assert beta["latest_rolling_3m_net_cents"] == 60000
    assert beta["annualised_run_rate_cents"] == 240000
    assert beta["prior_quarter_net_cents"] == 150000
    assert beta["quarter_change_cents"] == -90000
    assert beta["quarter_change_percent"] == -60.0
    assert beta["direction"] == "declining"
    assert beta["first_half_share_percent"] == 46.88
    assert beta["second_half_share_percent"] == 22.22
    assert beta["share_change_points"] == -24.66
    assert beta["reasons"] == ["declining", "share_falling"]

    gamma = rows["GAMMA"]
    assert gamma["direction"] == "stable"
    assert gamma["latest_rolling_3m_net_cents"] == 60000
    assert gamma["quarter_change_cents"] == 0
    assert gamma["quarter_change_percent"] == 0.0
    assert gamma["share_change_points"] == 3.47
    assert gamma["reasons"] == ["blocked_customer"]

    delta = rows["DELTA"]
    assert delta["direction"] == "insufficient_data"
    assert delta["latest_rolling_3m_net_cents"] == 0
    assert delta["annualised_run_rate_cents"] == 0
    assert delta["prior_quarter_net_cents"] == 50000
    assert delta["quarter_change_percent"] == -100.0
    assert delta["share_change_points"] == -15.63
    assert delta["reasons"] == ["share_falling", "volatile"]

    epsilon = rows["EPSILON"]
    assert epsilon["net_cents"] == 0
    assert epsilon["latest_rolling_3m_net_cents"] == 0
    assert epsilon["quarter_change_percent"] is None
    assert epsilon["gross_share_percent"] == 0.0
    assert epsilon["core_share_percent"] is None
    assert epsilon["reasons"] == ["no_revenue"]


def test_yield_fleet_concentration_and_totals_exact(world: Store) -> None:
    report = customer_revenue_trend.revenue_trend_report(world, START, END)
    rows = _by_code(report)
    alpha = rows["ALPHA"]
    # One rental billed in six months is one rental, not six.
    assert alpha["rental_count"] == 1
    assert alpha["charge_count"] == 8
    assert alpha["average_net_per_rental_cents"] == 210000.0
    assert alpha["average_net_per_charge_cents"] == 26250.0
    february = alpha["months"][1]
    assert february["gross_revenue_cents"] == 25000
    assert february["credits_cents"] == 5000
    assert february["average_net_per_rental_cents"] == 20000.0
    assert february["average_net_per_charge_cents"] == 6666.67
    assert rows["EPSILON"]["average_net_per_rental_cents"] is None
    assert rows["EPSILON"]["average_net_per_charge_cents"] is None

    fleet = report["fleet_months"]
    assert [month["net_cents"] for month in fleet] == [90000, 90000, 140000, 90000, 90000, 90000]
    assert_month_fields(fleet, rolling_3m_net_cents=[None, None, 320000, 320000, 320000, 270000])
    assert fleet[0]["top_gross_customer"] == "BETA"
    assert fleet[0]["top_gross_share_percent"] == 66.67
    assert fleet[0]["gross_hhi"] == 5061.73
    june = fleet[5]
    assert june["active_customer_count"] == 3
    assert june["active_customer_share_percent"] == 60.0
    assert june["average_net_per_active_customer_cents"] == 30000.0
    assert june["average_net_per_rental_cents"] == 30000.0
    assert june["top_gross_customer"] == "ALPHA"
    assert june["top_gross_share_percent"] == 66.67
    assert june["gross_hhi"] == 5061.73

    totals = report["totals"]
    assert totals["customer_count"] == 5
    assert totals["active_customer_count"] == 4
    assert totals["month_count"] == 6
    assert totals["gross_revenue_cents"] == 595000
    assert totals["credits_cents"] == 5000
    assert totals["net_cents"] == 590000
    assert totals["core_cents"] == 590000
    assert totals["friction_cents"] == 0
    assert totals["rental_cents"] == 590000
    assert totals["damage_cents"] == 0
    assert totals["charge_count"] == 21
    assert totals["rental_count"] == 4
    assert_direction_counts(totals, improving=1, stable=1, declining=1, insufficient_data=2)
    assert totals["top_customer"] == "ALPHA"
    assert totals["top_gross_customer"] == "ALPHA"
    assert totals["top_gross_share_percent"] == 36.13
    assert totals["gross_hhi"] == 3028.74
    assert totals["latest_rolling_3m_net_cents"] == 270000
    assert totals["annualised_run_rate_cents"] == 1080000
    for row in report["customers"]:
        assert sum(month["net_cents"] for month in row["months"]) == row["net_cents"]


def test_partial_months_filter_limit_single_and_rows(world: Store) -> None:
    partial = customer_revenue_trend.revenue_trend_report(
        world,
        datetime(2026, 2, 15, tzinfo=timezone.utc),
        datetime(2026, 4, 15, tzinfo=timezone.utc),
    )
    assert [segment["complete"] for segment in partial["months"]] == [False, True, False]
    assert partial["totals"]["net_cents"] == 230000
    alpha = _by_code(partial)["ALPHA"]
    assert [month["net_cents"] for month in alpha["months"]] == [0, 30000, 40000]
    assert alpha["latest_rolling_3m_net_cents"] == 70000
    assert alpha["prior_quarter_net_cents"] is None
    assert alpha["quarter_change_cents"] is None

    report = customer_revenue_trend.revenue_trend_report(world, START, END, customer_code="BETA")
    assert [row["customer_code"] for row in report["customers"]] == ["BETA"]
    assert report["customers"][0]["rank"] == 2
    assert report["totals"]["net_cents"] == 590000
    assert report["fleet_months"][0]["top_gross_customer"] == "BETA"

    assert_trend_limited(
        customer_revenue_trend.revenue_trend_report,
        world,
        START,
        END,
        "customers",
        "customer_code",
        ["ALPHA", "BETA"],
        limit=2,
        count_field="customer_count",
        count=2,
        totals={"customer_count": 5},
    )

    single = assert_trend_single(
        customer_revenue_trend.customer_revenue_trend,
        world,
        "GAMMA",
        START,
        END,
        "customer",
        "customer_code",
        3,
    )
    assert single["customer"]["annualised_run_rate_cents"] == 240000
    assert single["totals"]["net_cents"] == 590000

    rows = customer_revenue_trend.revenue_trend_rows(report)
    assert len(rows) == 6
    assert rows[0]["customer_code"] == "BETA"
    assert rows[0]["rank"] == 2
    assert rows[0]["direction"] == "declining"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cents"] == 60000
    assert rows[5]["rolling_3m_net_cents"] == 60000
    with raises_code(ValidationError, "bad_report"):
        customer_revenue_trend.revenue_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_revenue_trend.revenue_trend_rows(
            {"customers": [{"customer_code": "ALPHA", "months": [{"month": "2026-01"}]}]}
        )
    with raises_code(NotFoundError, "customer_not_found"):
        customer_revenue_trend.revenue_trend_report(world, START, END, customer_code="NOPE-1")


def test_offset_text_and_read_only(world: Store) -> None:
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = customer_revenue_trend.revenue_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert report["totals"]["net_cents"] == 590000
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def test_empty_store_and_single_month(store: Store) -> None:
    empty = customer_revenue_trend.revenue_trend_report(store, START, END)
    assert empty["customers"] == []
    assert empty["totals"]["net_cents"] == 0
    assert empty["totals"]["top_customer"] is None
    assert empty["totals"]["top_gross_customer"] is None
    assert empty["totals"]["gross_hhi"] is None
    assert empty["fleet_months"][5]["rolling_3m_net_cents"] == 0
    assert empty["fleet_months"][5]["active_customer_share_percent"] is None

    customer = insert_customer(store, "SOLO")
    _rental(store, customer, [("rental", 12000, "2026-01-05T09:00:00Z")])
    single = customer_revenue_trend.revenue_trend_report(
        store, START, datetime(2026, 2, 1, tzinfo=timezone.utc)
    )
    solo = single["customers"][0]
    assert solo["latest_rolling_3m_net_cents"] is None
    assert solo["annualised_run_rate_cents"] is None
    assert solo["prior_quarter_net_cents"] is None
    assert solo["months"][0]["rolling_3m_net_cents"] is None
    assert single["totals"]["latest_rolling_3m_net_cents"] is None
    assert single["totals"]["annualised_run_rate_cents"] is None


def test_validation(world: Store) -> None:
    report = customer_revenue_trend.revenue_trend_report
    assert_trend_validation(report, world, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z")
    with raises_code(ValidationError, "bad_code"):
        report(world, START, END, customer_code="not a code")
