"""Customer profit trend: exact months, direct costs and direction."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

import pytest

from conftest import (
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_payment,
    insert_returned_rental,
    raises_code,
)
from kitward import customer_profit_trend
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 5, 1, tzinfo=timezone.utc)
# Replacement 365000 over the default ten 365-day years wears exactly
# 100 cents per hire day, so ten-day hires cost 1000 cents each.
MONTHS = ("2026-01", "2026-02", "2026-03", "2026-04")


def _hire(
    store: Store,
    rental_id: int,
    customer_id: int,
    asset_id: int,
    month: int,
    charge_cents: int,
) -> None:
    """One ten-day returned hire billed inside its month."""
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        [asset_id],
        checked_out_at=f"2026-{month:02d}-01T00:00:00Z",
        due_at=f"2026-{month:02d}-11T00:00:00Z",
        deposit_held_cents=0,
    )
    insert_charge(store, rental_id, "rental", charge_cents, f"2026-{month:02d}-05T09:00:00Z")


@pytest.fixture()
def world(store: Store) -> Store:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category, replacement_cents=365000)
    alpha = insert_customer(store, "ALPHA")
    for index, amount in enumerate((10000, 20000, 30000, 40000), start=1):
        _hire(store, index, alpha, asset, index, amount)
    insert_charge(store, 2, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_payment(store, alpha, 1, "writeoff", 1000, "2026-01-20T09:00:00Z")
    beta = insert_customer(store, "BETA")
    for index, amount in enumerate((40000, 30000, 20000, 10000), start=1):
        _hire(store, 10 + index, beta, asset, index, amount)
    gamma = insert_customer(store, "GAMMA")
    for index in range(1, 5):
        _hire(store, 20 + index, gamma, asset, index, 20000)
    delta = insert_customer(store, "DELTA")
    _hire(store, 31, delta, asset, 3, 5000)
    insert_payment(store, delta, 31, "writeoff", 8000, "2026-03-20T09:00:00Z")
    insert_customer(store, "EPSILON")
    zeta = insert_customer(store, "ZETA")
    store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (41, ?, '2026-04-01T00:00:00Z', '2026-04-11T00:00:00Z', 'fulfilled', "
        "'2025-12-01T00:00:00Z')",
        (zeta,),
    )
    store.connection.execute(
        "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
        "deposit_cents) VALUES (41, ?, 10000, 0)",
        (asset,),
    )
    store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (41, 41, "
        "'2026-04-01T00:00:00Z', '2026-04-11T00:00:00Z', NULL, 'out', 0, "
        "'2025-12-01T00:00:00Z')"
    )
    insert_charge(store, 41, "rental", 5000, "2026-04-05T09:00:00Z")
    return store


def _by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def test_profit_months_direction_and_ranking_exact(world: Store) -> None:
    report = customer_profit_trend.customer_profit_trend_report(world, START, END)
    assert [month["month"] for month in report["months"]] == list(MONTHS)
    assert all(month["complete"] for month in report["months"])
    assert [(row["rank"], row["customer_code"]) for row in report["customers"]] == [
        (1, "BETA"),
        (2, "ALPHA"),
        (3, "GAMMA"),
        (4, "ZETA"),
        (5, "EPSILON"),
        (6, "DELTA"),
    ]
    rows = _by_code(report)

    alpha = rows["ALPHA"]
    assert [month["net_revenue_cents"] for month in alpha["months"]] == [
        10000, 20000, 30000, 40000]  # fmt: skip
    assert [month["depreciation_cents"] for month in alpha["months"]] == [1000] * 4
    assert [month["writeoff_cents"] for month in alpha["months"]] == [1000, 0, 0, 0]
    assert [month["profit_cents"] for month in alpha["months"]] == [
        8000, 19000, 29000, 39000]  # fmt: skip
    assert [month["cumulative_profit_cents"] for month in alpha["months"]] == [
        8000, 27000, 56000, 95000]  # fmt: skip
    assert [month["change_cents"] for month in alpha["months"]] == [
        None, 11000, 10000, 10000]  # fmt: skip
    assert [month["change_percent"] for month in alpha["months"]] == [
        None, 137.5, 52.63, 34.48]  # fmt: skip
    assert [month["share_of_fleet_profit_percent"] for month in alpha["months"]] == [
        12.12, 28.36, 46.03, 54.93]  # fmt: skip
    february = alpha["months"][1]
    assert february["gross_revenue_cents"] == 25000
    assert february["credits_cents"] == 5000
    assert february["margin_percent"] == 95.0
    assert alpha["gross_revenue_cents"] == 105000
    assert alpha["credits_cents"] == 5000
    assert alpha["net_revenue_cents"] == 100000
    assert alpha["direct_costs_cents"] == 5000
    assert alpha["profit_cents"] == 95000
    assert alpha["margin_percent"] == 95.0
    assert alpha["writeoff_rate_percent"] == 0.95
    assert alpha["hire_days"] == 40.0
    assert alpha["rental_count"] == 4
    assert alpha["charge_count"] == 6
    assert alpha["direction"] == "improving"
    assert alpha["slope_cents_per_month"] == 10300.0
    assert alpha["intercept_cents"] == 8300.0
    assert alpha["mean_monthly_profit_cents"] == 23750.0
    assert alpha["first_half_profit_cents"] == 27000
    assert alpha["second_half_profit_cents"] == 68000
    assert alpha["momentum_cents"] == 41000
    assert alpha["momentum_percent"] == 151.85
    assert alpha["volatility_cents"] == 11519.01
    assert alpha["coefficient_of_variation_percent"] == 48.5
    assert alpha["peak_month"] == "2026-04"
    assert alpha["trough_month"] == "2026-01"
    assert alpha["profitable_month_count"] == 4
    assert alpha["reasons"] == ["writeoff_present"]
    assert alpha["share_of_fleet_profit_percent"] == 35.58

    beta = rows["BETA"]
    assert [month["profit_cents"] for month in beta["months"]] == [
        39000, 29000, 19000, 9000]  # fmt: skip
    assert beta["profit_cents"] == 96000
    assert beta["direction"] == "declining"
    assert beta["slope_cents_per_month"] == -10000.0
    assert beta["momentum_cents"] == -40000
    assert beta["momentum_percent"] == -58.82
    assert beta["reasons"] == ["profit_declining"]

    gamma = rows["GAMMA"]
    assert gamma["profit_cents"] == 76000
    assert gamma["direction"] == "stable"
    assert gamma["slope_cents_per_month"] == 0.0
    assert gamma["volatility_cents"] == 0.0

    delta = rows["DELTA"]
    assert [month["profit_cents"] for month in delta["months"]] == [0, 0, -4000, 0]
    assert delta["profit_cents"] == -4000
    assert delta["margin_percent"] == -80.0
    assert delta["writeoff_rate_percent"] == 160.0
    assert delta["direction"] == "insufficient_data"
    assert delta["active_month_count"] == 1
    assert delta["loss_month_count"] == 1
    assert delta["reasons"] == ["loss_making", "writeoff_present"]

    zeta = rows["ZETA"]
    assert zeta["profit_cents"] == 4000
    assert zeta["provisional_rental_count"] == 1
    assert zeta["direction"] == "insufficient_data"
    assert zeta["reasons"] == ["provisional_rentals"]

    epsilon = rows["EPSILON"]
    assert epsilon["profit_cents"] == 0
    assert epsilon["margin_percent"] is None
    assert epsilon["peak_month"] is None
    assert epsilon["reasons"] == ["no_activity"]


def test_fleet_months_and_totals_reconcile(world: Store) -> None:
    report = customer_profit_trend.customer_profit_trend_report(world, START, END)
    assert [month["profit_cents"] for month in report["months"]] == [
        66000, 67000, 63000, 71000]  # fmt: skip
    assert [month["net_revenue_cents"] for month in report["months"]] == [
        70000, 70000, 75000, 75000]  # fmt: skip
    assert [month["margin_percent"] for month in report["months"]] == [
        94.29, 95.71, 84.0, 94.67]  # fmt: skip
    totals = report["totals"]
    assert totals["gross_revenue_cents"] == 295000
    assert totals["credits_cents"] == 5000
    assert totals["net_revenue_cents"] == 290000
    assert totals["writeoff_cents"] == 9000
    assert totals["depreciation_cents"] == 14000
    assert totals["direct_costs_cents"] == 23000
    assert totals["profit_cents"] == 267000
    assert totals["margin_percent"] == 92.07
    assert totals["customer_count"] == 6
    assert totals["active_customer_count"] == 5
    assert totals["profitable_customer_count"] == 4
    assert totals["loss_making_customer_count"] == 1
    assert totals["rental_count"] == 14
    assert totals["provisional_rental_count"] == 1
    assert totals["charge_count"] == 16
    assert totals["direction_counts"] == {
        "improving": 1, "stable": 1, "declining": 1, "insufficient_data": 3}  # fmt: skip
    # Customer months, fleet months and totals are the same cents.
    assert (
        sum(month["profit_cents"] for row in report["customers"] for month in row["months"])
        == totals["profit_cents"]
    )


def test_limit_filter_single_and_rows(world: Store) -> None:
    limited = customer_profit_trend.customer_profit_trend_report(world, START, END, limit=2)
    assert [row["customer_code"] for row in limited["customers"]] == ["BETA", "ALPHA"]
    assert limited["totals"]["profit_cents"] == 267000

    filtered = customer_profit_trend.customer_profit_trend_report(
        world, START, END, customer_code="ALPHA"
    )
    assert [row["customer_code"] for row in filtered["customers"]] == ["ALPHA"]
    assert filtered["customers"][0]["rank"] == 2
    assert filtered["totals"]["profit_cents"] == 267000

    single = customer_profit_trend.customer_profit_trend(world, "DELTA", START, END)
    assert single["customer"]["rank"] == 6
    assert single["customer"]["profit_cents"] == -4000
    assert single["totals"]["profit_cents"] == 267000

    report = customer_profit_trend.customer_profit_trend_report(world, START, END)
    rows = customer_profit_trend.customer_profit_trend_rows(report)
    assert len(rows) == 24
    assert sum(row["profit_cents"] for row in rows) == 267000
    assert rows[0]["customer_code"] == "BETA"
    assert rows[0]["month"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        customer_profit_trend.customer_profit_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_profit_trend.customer_profit_trend_rows({"customers": [{"months": ["nope"]}]})


def test_partial_months_and_offset_equivalence(world: Store) -> None:
    report = customer_profit_trend.customer_profit_trend_report(
        world,
        datetime(2026, 1, 15, tzinfo=timezone.utc),
        datetime(2026, 2, 15, tzinfo=timezone.utc),
    )
    assert [month["month"] for month in report["months"]] == ["2026-01", "2026-02"]
    assert [month["complete"] for month in report["months"]] == [False, False]
    # January charges predate the window and its hires have ended, but
    # the 20 January write-off falls inside it; February is whole for
    # every hire and charge in it.
    assert [month["profit_cents"] for month in report["months"]] == [-1000, 67000]

    offset = timezone(timedelta(hours=2))
    shifted = customer_profit_trend.customer_profit_trend_report(
        world,
        datetime(2026, 1, 1, 2, tzinfo=offset),
        datetime(2026, 5, 1, 2, tzinfo=offset),
    )
    assert shifted["totals"]["profit_cents"] == 267000
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"


def test_read_only_and_empty_store(store: Store) -> None:
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = customer_profit_trend.customer_profit_trend_report(store, START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert report["customers"] == []
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert [month["profit_cents"] for month in report["months"]] == [0, 0, 0, 0]


class _Offsetless(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_validation_matrix(world: Store) -> None:
    report = customer_profit_trend.customer_profit_trend_report
    with raises_code(ValidationError, "bad_time"):
        report(world, "2026-01-01T00:00:00.500Z", END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 1, 1), END)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 1, 1, tzinfo=_Offsetless()), END)
    with raises_code(ValidationError, "bad_window"):
        report(world, END, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START)
    with raises_code(ValidationError, "bad_window"):
        report(world, START, START + timedelta(days=3661))
    for bad_life in (0, 101, True):
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END, life_years=bad_life)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=10**5000)
    for bad_limit in (0, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            report(world, START, END, limit=bad_limit)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, limit=10**5000)
    with raises_code(NotFoundError, "customer_not_found"):
        report(world, START, END, customer_code="NOPE")
