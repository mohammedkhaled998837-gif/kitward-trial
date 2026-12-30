"""Customer cancellation trend: exact rates, slope, notice and value."""

from __future__ import annotations

from conftest import TREND_JUL_END as END
from conftest import TREND_START as START
from conftest import (
    assert_count_values,
    assert_customer_rate_filter_limit_single_rows,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_offset_same_totals,
    assert_trend_validation,
    book_with_notice,
    by_code,
    month_field,
    read_only,
    seed_customer_rate_registry,
    trend_world,
)
from kitward.customer_cancellation_trend import (
    customer_cancellation_trend,
    customer_cancellation_trend_report,
    customer_cancellation_trend_rows,
)
from kitward.store import Store
from trend_seeders import assert_trend_partial


def _booking(
    store: Store,
    customer_id: int,
    asset_id: int,
    *,
    month: int,
    cancelled: bool,
    notice_days: float | None,
) -> None:
    book_with_notice(
        store,
        customer_id,
        asset_id,
        created=f"2026-{month:02d}-02T09:00:00Z",
        starts=f"2026-{month:02d}-12T09:00:00Z",
        ends=f"2026-{month:02d}-14T09:00:00Z",
        status="cancelled" if cancelled else "confirmed",
        quoted_cents=10000,
        daily_rate_cents=5000,
        notice_days=notice_days if cancelled else None,
    )


def _seed(store: Store) -> None:
    gen, saw, alpha, beta, gamma = seed_customer_rate_registry(store)
    # ALPHA cancels 1..6 of 10 a month (12h notice); BETA mirrors 6..1
    # (9 days' notice). Each hire is two days on one asset, 100.00 quoted.
    for month in range(1, 7):
        for index in range(10):
            _booking(store, alpha, gen, month=month, cancelled=index < month, notice_days=0.5)
            _booking(store, beta, saw, month=month, cancelled=index < 7 - month, notice_days=9)
    # Blocked GAMMA: two January bookings, both cancelled, no audit row.
    for _ in range(2):
        _booking(store, gamma, gen, month=1, cancelled=True, notice_days=None)


world = trend_world(_seed)


def test_exact_trend(world: Store) -> None:
    with read_only(world):
        report = customer_cancellation_trend_report(world, START, END)
    entries = by_code(report["customers"], "customer_code")
    alpha, beta, gamma, empty = (entries[code] for code in ("ALPHA", "BETA", "GAMMA", "EMPTY"))

    assert_month_fields(
        alpha["months"], cancellation_rate_percent=[10.0, 20.0, 30.0, 40.0, 50.0, 60.0]
    )
    assert alpha["bookings"] == 60 and alpha["cancelled"] == 21 and alpha["kept"] == 39
    assert alpha["cancellation_rate_percent"] == 35.0
    assert alpha["slope_points_per_month"] == 10.0
    assert alpha["intercept_percent"] == 10.0
    # Half shares: 6 of 23, then 15 of 21.
    assert_fields(
        alpha,
        direction="strong_worsening",
        first_half_rate_percent=20.0,
        second_half_rate_percent=50.0,
        half_rate_change_points=30.0,
        first_half_share_percent=26.09,
        second_half_share_percent=71.43,
        share_shift_points=45.34,
        recent_momentum_points=30.0,
        volatility_points=17.08,
        coefficient_of_variation_percent=48.8,
        peak_month="2026-06",
        peak_rate_percent=60.0,
        trough_month="2026-01",
        trough_rate_percent=10.0,
    )
    assert alpha["quoted_cents"] == 600000
    assert alpha["cancelled_quoted_cents"] == 210000
    assert alpha["cancelled_quoted_share_percent"] == 35.0
    assert alpha["released_asset_days"] == 42.0
    assert alpha["short_notice_count"] == 21 and alpha["unknown_notice_count"] == 0
    assert alpha["mean_notice_days"] == 0.5
    assert alpha["share_percent"] == 47.73  # 21 of 44
    assert alpha["rank"] == 1
    assert_fields(
        alpha,
        reasons=[
            "cancellation_rate_rising",
            "high_cancellation_rate",
            "repeat_canceller",
            "short_notice",
            "share_gaining",
            "recent_surge",
        ],
    )

    assert beta["slope_points_per_month"] == -10.0
    assert beta["direction"] == "strong_improving"
    assert beta["half_rate_change_points"] == -30.0
    assert beta["recent_momentum_points"] == -30.0
    assert beta["short_notice_count"] == 0 and beta["mean_notice_days"] == 9.0
    assert beta["rank"] == 2
    assert_fields(
        beta,
        reasons=[
            "cancellation_rate_falling",
            "high_cancellation_rate",
            "repeat_canceller",
            "share_losing",
            "recent_drop",
        ],
    )

    assert gamma["bookings"] == 2 and gamma["cancelled"] == 2
    assert gamma["cancellation_rate_percent"] == 100.0
    assert gamma["direction"] == "insufficient_data"
    assert gamma["booked_months"] == 1
    assert gamma["unknown_notice_count"] == 2 and gamma["mean_notice_days"] is None
    assert gamma["months"][1]["cancellation_rate_percent"] is None
    assert gamma["rank"] == 3
    assert_fields(
        gamma,
        reasons=[
            "blocked_customer",
            "high_cancellation_rate",
            "unknown_notice",
            "share_losing",
            "sparse",
        ],
    )

    assert empty["direction"] == "no_bookings" and empty["rank"] == 4
    assert empty["cancellation_rate_percent"] is None
    assert empty["slope_points_per_month"] is None
    assert empty["reasons"] == ["no_bookings"]

    fleet = report["months"]
    assert month_field(fleet, "bookings") == [22, 20, 20, 20, 20, 20]
    assert month_field(fleet, "cancelled") == [9, 7, 7, 7, 7, 7]
    assert fleet[0]["cancellation_rate_percent"] == 40.91
    assert all(month_field(fleet, "complete"))
    totals = report["totals"]
    assert totals["bookings"] == 122 and totals["cancelled"] == 44
    assert totals["cancellation_rate_percent"] == 36.07
    assert totals["quoted_cents"] == 1220000
    assert totals["cancelled_quoted_cents"] == 440000
    assert totals["released_asset_seconds"] == 44 * 2 * 86400
    assert totals["short_notice_count"] == 21
    assert totals["unknown_notice_count"] == 2
    assert totals["customers_with_cancellations"] == 3
    assert totals["blocked_customers_with_cancellations"] == 1
    assert totals["repeat_cancellers"] == 2
    assert totals["fastest_worsening_customer"] == "ALPHA"
    assert totals["most_improving_customer"] == "BETA"
    assert totals["top_canceller"] == "ALPHA"
    assert totals["top_canceller_share_percent"] == 47.73
    assert totals["cancellation_concentration_hhi"] == 4576.45
    assert_count_values(
        totals,
        "direction_counts",
        strong_worsening=1,
        strong_improving=1,
        insufficient_data=1,
        no_bookings=1,
    )


def test_filters_limit_single_rows(world: Store) -> None:
    assert_customer_rate_filter_limit_single_rows(
        customer_cancellation_trend_report,
        customer_cancellation_trend,
        customer_cancellation_trend_rows,
        world,
        START,
        END,
        count_field="bookings",
        bad_field="cancelled",
        no_direction="no_bookings",
    )


def test_partial_months_and_empty_store(world: Store) -> None:
    report = assert_trend_partial(customer_cancellation_trend_report, world, labels=False)
    # January cohort/returns fall before the window opens.
    assert month_field(report["months"], "bookings") == [0, 20, 20]
    assert report["months"][0]["cancellation_rate_percent"] is None


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        customer_cancellation_trend_report,
        store,
        START,
        END,
        "customers",
        bookings=0,
        cancellation_rate_percent=None,
        top_canceller=None,
        cancellation_concentration_hhi=None,
    )


def test_offset_equivalence(world: Store) -> None:
    assert_offset_same_totals(
        customer_cancellation_trend_report,
        world,
        START,
        END,
        "2026-01-01T02:00:00+02:00",
        "2026-07-01T02:00:00+02:00",
    )


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_cancellation_trend_report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-07-01T00:00:00Z",
        filters={"depot_code": "NOPE", "category_code": "NOPE", "customer_code": "NOPE"},
    )
