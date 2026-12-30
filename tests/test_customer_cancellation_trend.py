"""Customer cancellation trend: exact rates, slope, notice and value."""

from __future__ import annotations

from datetime import datetime, timezone

from conftest import (
    assert_trend_validation,
    audit_count,
    book_with_notice,
    by_code,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    month_field,
    raises_code,
)
from kitward.customer_cancellation_trend import (
    customer_cancellation_trend,
    customer_cancellation_trend_report,
    customer_cancellation_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 7, 1, tzinfo=timezone.utc)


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
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    # ALPHA cancels 1..6 of 10 a month (12h notice); BETA mirrors 6..1
    # (9 days' notice). Each hire is two days on one asset, 100.00 quoted.
    for month in range(1, 7):
        for index in range(10):
            _booking(
                store,
                alpha,
                gen,
                month=month,
                cancelled=index < month,
                notice_days=0.5,
            )
            _booking(
                store,
                beta,
                saw,
                month=month,
                cancelled=index < 7 - month,
                notice_days=9,
            )
    # Blocked GAMMA: two January bookings, both cancelled, no audit row.
    for _ in range(2):
        _booking(store, gamma, gen, month=1, cancelled=True, notice_days=None)


def test_exact_trend(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = customer_cancellation_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only
    entries = by_code(report["customers"], "customer_code")
    alpha, beta, gamma, empty = (entries[code] for code in ("ALPHA", "BETA", "GAMMA", "EMPTY"))

    assert month_field(alpha["months"], "cancellation_rate_percent") == [
        10.0,
        20.0,
        30.0,
        40.0,
        50.0,
        60.0,
    ]
    assert alpha["bookings"] == 60 and alpha["cancelled"] == 21 and alpha["kept"] == 39
    assert alpha["cancellation_rate_percent"] == 35.0
    assert alpha["slope_points_per_month"] == 10.0
    assert alpha["intercept_percent"] == 10.0
    assert alpha["direction"] == "strong_worsening"
    assert alpha["first_half_rate_percent"] == 20.0
    assert alpha["second_half_rate_percent"] == 50.0
    assert alpha["half_rate_change_points"] == 30.0
    assert alpha["first_half_share_percent"] == 26.09  # 6 of 23
    assert alpha["second_half_share_percent"] == 71.43  # 15 of 21
    assert alpha["share_shift_points"] == 45.34
    assert alpha["recent_momentum_points"] == 30.0
    assert alpha["volatility_points"] == 17.08
    assert alpha["coefficient_of_variation_percent"] == 48.8
    assert alpha["peak_month"] == "2026-06" and alpha["peak_rate_percent"] == 60.0
    assert alpha["trough_month"] == "2026-01" and alpha["trough_rate_percent"] == 10.0
    assert alpha["quoted_cents"] == 600000
    assert alpha["cancelled_quoted_cents"] == 210000
    assert alpha["cancelled_quoted_share_percent"] == 35.0
    assert alpha["released_asset_days"] == 42.0
    assert alpha["short_notice_count"] == 21 and alpha["unknown_notice_count"] == 0
    assert alpha["mean_notice_days"] == 0.5
    assert alpha["share_percent"] == 47.73  # 21 of 44
    assert alpha["rank"] == 1
    assert alpha["reasons"] == [
        "cancellation_rate_rising",
        "high_cancellation_rate",
        "repeat_canceller",
        "short_notice",
        "share_gaining",
        "recent_surge",
    ]

    assert beta["slope_points_per_month"] == -10.0
    assert beta["direction"] == "strong_improving"
    assert beta["half_rate_change_points"] == -30.0
    assert beta["recent_momentum_points"] == -30.0
    assert beta["short_notice_count"] == 0 and beta["mean_notice_days"] == 9.0
    assert beta["rank"] == 2
    assert beta["reasons"] == [
        "cancellation_rate_falling",
        "high_cancellation_rate",
        "repeat_canceller",
        "share_losing",
        "recent_drop",
    ]

    assert gamma["bookings"] == 2 and gamma["cancelled"] == 2
    assert gamma["cancellation_rate_percent"] == 100.0
    assert gamma["direction"] == "insufficient_data"
    assert gamma["booked_months"] == 1
    assert gamma["unknown_notice_count"] == 2 and gamma["mean_notice_days"] is None
    assert gamma["months"][1]["cancellation_rate_percent"] is None
    assert gamma["rank"] == 3
    assert gamma["reasons"] == [
        "blocked_customer",
        "high_cancellation_rate",
        "unknown_notice",
        "share_losing",
        "sparse",
    ]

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
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improving"] == 1
    assert totals["direction_counts"]["insufficient_data"] == 1
    assert totals["direction_counts"]["no_bookings"] == 1


def test_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    north = customer_cancellation_trend_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["bookings"] == 62 and north["totals"]["cancelled"] == 23
    assert by_code(north["customers"], "customer_code")["BETA"]["direction"] == "no_bookings"
    lift = customer_cancellation_trend_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["bookings"] == 60 and lift["totals"]["cancelled"] == 21

    limited = customer_cancellation_trend_report(store, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["totals"]["cancelled"] == 44

    single = customer_cancellation_trend(store, "BETA", START, END)
    assert single["rank"] == 2 and single["fleet_cancelled"] == 44
    assert single["direction"] == "strong_improving"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_cancellation_trend(store, "NOPE", START, END)

    rows = customer_cancellation_trend_rows(customer_cancellation_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(row["bookings"] for row in rows) == 122
    assert sum(row["cancelled"] for row in rows) == 44
    with raises_code(ValidationError, "bad_report"):
        customer_cancellation_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_cancellation_trend_rows({"customers": [{"customer_code": "X"}]})


def test_partial_months_and_empty_store(store: Store) -> None:
    _seed(store)
    report = customer_cancellation_trend_report(
        store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z"
    )
    assert month_field(report["months"], "complete") == [False, True, False]
    # January cohort was created on the 2nd, before the window opens.
    assert month_field(report["months"], "bookings") == [0, 20, 20]
    assert report["months"][0]["cancellation_rate_percent"] is None


def test_empty_store(store: Store) -> None:
    report = customer_cancellation_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["bookings"] == 0
    assert report["totals"]["cancellation_rate_percent"] is None
    assert report["totals"]["top_canceller"] is None
    assert report["totals"]["cancellation_concentration_hhi"] is None


def test_offset_equivalence(store: Store) -> None:
    _seed(store)
    utc = customer_cancellation_trend_report(store, START, END)
    offset = customer_cancellation_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert offset["totals"] == utc["totals"]
    assert offset["starts_at"] == utc["starts_at"]


def test_validation(store: Store) -> None:
    _seed(store)
    assert_trend_validation(
        customer_cancellation_trend_report,
        store,
        "2026-01-01T00:00:00Z",
        "2026-07-01T00:00:00Z",
    )
    for kwargs, code in (
        ({"depot_code": "NOPE"}, "depot_not_found"),
        ({"category_code": "NOPE"}, "category_not_found"),
        ({"customer_code": "NOPE"}, "customer_not_found"),
    ):
        with raises_code(NotFoundError, code):
            customer_cancellation_trend_report(store, START, END, **kwargs)
