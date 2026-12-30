"""Customer late trend: exact rates, slope, grace and late money."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    hire_returned_at,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_still_out_hire,
    month_field,
    raises_code,
)
from kitward.customer_late_trend import (
    customer_late_trend,
    customer_late_trend_report,
    customer_late_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = datetime(2026, 1, 1, tzinfo=timezone.utc)
END = datetime(2026, 7, 1, tzinfo=timezone.utc)
CREATED = "2025-12-01T09:00:00Z"
STAMP = "%Y-%m-%dT%H:%M:%SZ"
_ids = [0]


def _return(
    store: Store,
    customer_id: int,
    asset_id: int,
    *,
    month: int,
    kind: str,
    charged_cents: int = 0,
) -> None:
    """One returned rental due on the 10th at 09:00 UTC.

    ``late`` comes back on the 13th (three billable days at the
    50.00 daily rate), ``grace`` ninety minutes after due, and
    ``on_time`` exactly at due.
    """
    _ids[0] += 1
    rental_id = _ids[0]
    due = datetime(2026, month, 10, 9, tzinfo=timezone.utc)
    returned = {
        "late": due + timedelta(days=3),
        "grace": due + timedelta(minutes=90),
        "on_time": due,
    }[kind]
    hire_returned_at(
        store,
        rental_id,
        customer_id,
        [asset_id],
        checked_out_at=CREATED,
        due_at=due.strftime(STAMP),
        returned_at=returned.strftime(STAMP),
        deposit_held_cents=0,
        daily_rate_cents=5000,
        line_deposit_cents=0,
        late_charge_cents=charged_cents,
    )


def _seed(store: Store) -> None:
    _ids[0] = 0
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
    # ALPHA is late 1..6 of 10 a month, charged in full; BETA
    # mirrors 6..1 with half of each late fee waived. One ALPHA
    # January return lands inside grace. Blocked GAMMA: two
    # January returns, both late, nothing charged.
    for month in range(1, 7):
        for index in range(10):
            kind = "late" if index < month else "on_time"
            if month == 1 and index == 1:
                kind = "grace"
            _return(
                store,
                alpha,
                gen,
                month=month,
                kind=kind,
                charged_cents=15000 if kind == "late" else 0,
            )
            beta_kind = "late" if index < 7 - month else "on_time"
            _return(
                store,
                beta,
                saw,
                month=month,
                kind=beta_kind,
                charged_cents=7500 if beta_kind == "late" else 0,
            )
    for _ in range(2):
        _return(store, gamma, gen, month=1, kind="late")
    # Still out past due at the window end: no cohort.
    insert_still_out_hire(store, alpha, [gen])


def test_exact_trend(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = customer_late_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only
    entries = by_code(report["customers"], "customer_code")
    alpha, beta, gamma, empty = (entries[code] for code in ("ALPHA", "BETA", "GAMMA", "EMPTY"))

    assert month_field(alpha["months"], "late_rate_percent") == [10.0, 20.0, 30.0, 40.0, 50.0, 60.0]
    assert alpha["returns"] == 60 and alpha["late"] == 21 and alpha["on_time"] == 39
    assert alpha["late_rate_percent"] == 35.0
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
    assert alpha["within_grace_count"] == 1 and alpha["early_count"] == 0
    assert alpha["total_late_days"] == 63 and alpha["mean_late_days"] == 3.0
    assert alpha["max_late_days"] == 3
    # Grace return adds its raw 5,400 seconds beside the late ones.
    assert alpha["total_late_seconds"] == 21 * 259200 + 5400
    assert alpha["mean_late_seconds"] == 259200.0
    assert alpha["median_late_seconds"] == 259200.0
    assert alpha["max_late_seconds"] == 259200
    assert alpha["late_charged_cents"] == 315000
    assert alpha["late_expected_cents"] == 315000
    assert alpha["late_variance_cents"] == 0
    assert alpha["share_percent"] == 47.73  # 21 of 44
    assert alpha["rank"] == 1
    assert alpha["reasons"] == [
        "late_rate_rising",
        "high_late_rate",
        "repeat_late",
        "share_gaining",
        "recent_surge",
    ]

    assert beta["slope_points_per_month"] == -10.0
    assert beta["direction"] == "strong_improving"
    assert beta["half_rate_change_points"] == -30.0
    assert beta["recent_momentum_points"] == -30.0
    assert beta["late_charged_cents"] == 157500
    assert beta["late_expected_cents"] == 315000
    assert beta["late_variance_cents"] == -157500
    assert beta["rank"] == 2
    assert beta["reasons"] == [
        "late_rate_falling",
        "high_late_rate",
        "repeat_late",
        "fees_waived",
        "share_losing",
        "recent_drop",
    ]

    assert gamma["returns"] == 2 and gamma["late"] == 2
    assert gamma["late_rate_percent"] == 100.0
    assert gamma["direction"] == "insufficient_data"
    assert gamma["returned_months"] == 1
    assert gamma["months"][1]["late_rate_percent"] is None
    assert gamma["late_charged_cents"] == 0
    assert gamma["late_expected_cents"] == 30000
    assert gamma["late_variance_cents"] == -30000
    assert gamma["rank"] == 3
    assert gamma["reasons"] == [
        "blocked_customer",
        "high_late_rate",
        "fees_waived",
        "share_losing",
        "sparse",
    ]

    assert empty["direction"] == "no_returns" and empty["rank"] == 4
    assert empty["late_rate_percent"] is None
    assert empty["slope_points_per_month"] is None
    assert empty["mean_late_days"] is None and empty["max_late_days"] is None
    assert empty["reasons"] == ["no_returns"]

    fleet = report["months"]
    assert month_field(fleet, "returns") == [22, 20, 20, 20, 20, 20]
    assert month_field(fleet, "late") == [9, 7, 7, 7, 7, 7]
    assert fleet[0]["late_rate_percent"] == 40.91
    assert all(month_field(fleet, "complete"))
    totals = report["totals"]
    assert totals["returns"] == 122 and totals["late"] == 44 and totals["on_time"] == 78
    assert totals["late_rate_percent"] == 36.07
    assert totals["within_grace_count"] == 1 and totals["early_count"] == 0
    assert totals["total_late_days"] == 132
    assert totals["late_charged_cents"] == 472500
    assert totals["late_expected_cents"] == 660000
    assert totals["late_variance_cents"] == -187500
    assert totals["unattributed_returns"] == 0
    assert totals["customers_with_late"] == 3
    assert totals["blocked_customers_with_late"] == 1
    assert totals["repeat_late_customers"] == 2
    assert totals["fastest_worsening_customer"] == "ALPHA"
    assert totals["most_improving_customer"] == "BETA"
    assert totals["top_late_customer"] == "ALPHA"
    assert totals["top_late_share_percent"] == 47.73
    assert totals["late_concentration_hhi"] == 4576.45
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improving"] == 1
    assert totals["direction_counts"]["insufficient_data"] == 1
    assert totals["direction_counts"]["no_returns"] == 1


def test_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    north = customer_late_trend_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["returns"] == 62 and north["totals"]["late"] == 23
    assert by_code(north["customers"], "customer_code")["BETA"]["direction"] == "no_returns"
    lift = customer_late_trend_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["returns"] == 60 and lift["totals"]["late"] == 21

    limited = customer_late_trend_report(store, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["totals"]["late"] == 44

    single = customer_late_trend(store, "BETA", START, END)
    assert single["rank"] == 2 and single["fleet_late"] == 44
    assert single["direction"] == "strong_improving"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_late_trend(store, "NOPE", START, END)

    rows = customer_late_trend_rows(customer_late_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(row["returns"] for row in rows) == 122
    assert sum(row["late"] for row in rows) == 44
    assert sum(row["late_charged_cents"] for row in rows) == 472500
    with raises_code(ValidationError, "bad_report"):
        customer_late_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_late_trend_rows({"customers": [{"customer_code": "X"}]})


def test_partial_months(store: Store) -> None:
    _seed(store)
    report = customer_late_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "complete") == [False, True, False]
    # January returns landed on the 10th/13th, before the window.
    assert month_field(report["months"], "returns") == [0, 20, 20]
    assert report["months"][0]["late_rate_percent"] is None


def test_empty_store(store: Store) -> None:
    report = customer_late_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["late_rate_percent"] is None
    assert report["totals"]["top_late_customer"] is None
    assert report["totals"]["late_concentration_hhi"] is None


def test_offset_equivalence(store: Store) -> None:
    _seed(store)
    utc = customer_late_trend_report(store, START, END)
    offset = customer_late_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert offset["totals"] == utc["totals"]
    assert offset["starts_at"] == utc["starts_at"]


def test_validation(store: Store) -> None:
    _seed(store)
    assert_trend_validation(
        customer_late_trend_report, store, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z"
    )
    for kwargs, code in (
        ({"depot_code": "NOPE"}, "depot_not_found"),
        ({"category_code": "NOPE"}, "category_not_found"),
        ({"customer_code": "NOPE"}, "customer_not_found"),
    ):
        with raises_code(NotFoundError, code):
            customer_late_trend_report(store, START, END, **kwargs)
