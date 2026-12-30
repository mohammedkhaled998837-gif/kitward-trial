"""Customer damage trend: exact rates, slope, credits and claims."""

from __future__ import annotations

from conftest import TREND_JUL_END_TEXT as END
from conftest import TREND_START_TEXT as START
from conftest import (
    assert_count_values,
    assert_customer_rate_filter_limit_single_rows,
    assert_customer_rate_partial,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_offset_same_totals,
    assert_trend_validation,
    by_code,
    hire_span,
    insert_charge,
    insert_still_out_hire,
    month_field,
    read_only,
    seed_customer_rate_registry,
    seed_monthly_damage_hires,
    trend_world,
)
from kitward.customer_damage_trend import (
    customer_damage_trend,
    customer_damage_trend_report,
    customer_damage_trend_rows,
)
from kitward.store import Store

ALPHA_DAMAGED = (1, 2, 3, 4, 5, 6)
BETA_DAMAGED = (6, 5, 4, 3, 2, 1)


def _seed(store: Store) -> None:
    gen, saw, alpha, beta, gamma = seed_customer_rate_registry(store)
    # ALPHA damages 1..6 of 10 a month at 200.00 gross, the January
    # one credited back 50.00 and claimed/settled beside it. BETA
    # mirrors 6..1 at 100.00. Blocked GAMMA: two January returns,
    # both severe at 3,000.00, no claims.
    claimed_rental = seed_monthly_damage_hires(
        store,
        alpha,
        gen,
        saw,
        first_damaged=ALPHA_DAMAGED,
        second_damaged=BETA_DAMAGED,
        first_gross_cents=20000,
        second_gross_cents=10000,
        second_customer=beta,
        per_month=10,
    )
    insert_charge(store, claimed_rental, "damage", -5000, "2026-01-10T00:00:00Z")
    for rental_id in (121, 122):
        hire_span(
            store, rental_id, gamma, [gen], "2026-01-08T00:00:00Z", "2026-01-10T00:00:00Z", 50000
        )
        insert_charge(store, rental_id, "damage", 300000, "2026-01-10T00:00:00Z")
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO claims(rental_id, asset_id, status, claimed_cents, "
            "assessed_cents, created_at, settled_at) VALUES (?, ?, 'settled', "
            "20000, 15000, '2026-01-12T09:00:00Z', '2026-01-20T09:00:00Z')",
            (claimed_rental, gen),
        )
    # Still out: no cohort, however much damage it may carry later.
    insert_still_out_hire(store, alpha, [gen])


world = trend_world(_seed)


def test_exact_trend(world: Store) -> None:
    with read_only(world):
        report = customer_damage_trend_report(world, START, END)
    entries = by_code(report["customers"], "customer_code")
    alpha, beta, gamma, empty = (entries[code] for code in ("ALPHA", "BETA", "GAMMA", "EMPTY"))

    assert_month_fields(alpha["months"], damage_rate_percent=[10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    assert alpha["returns"] == 60 and alpha["damaged"] == 21 and alpha["undamaged"] == 39
    assert alpha["damage_rate_percent"] == 35.0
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
    assert alpha["damage_gross_cents"] == 420000
    assert alpha["damage_credits_cents"] == 5000
    assert alpha["damage_net_cents"] == 415000
    assert alpha["months"][0]["damage_net_cents"] == 15000
    assert alpha["mean_gross_cents"] == 20000.0
    assert alpha["median_gross_cents"] == 20000.0
    assert alpha["max_gross_cents"] == 20000
    assert alpha["severity"] == {"minor": 0, "moderate": 21, "major": 0, "severe": 0}
    assert alpha["claims"] == 1 and alpha["claimed_cents"] == 20000
    assert alpha["assessed_cents"] == 15000 and alpha["settled_claims"] == 1
    assert alpha["recovery_cents"] == 15000 and alpha["recovery_percent"] == 75.0
    assert alpha["share_percent"] == 47.73  # 21 of 44
    assert alpha["rank"] == 1
    assert_fields(
        alpha,
        reasons=[
            "damage_rate_rising",
            "high_damage_rate",
            "repeat_damage",
            "credits_present",
            "share_gaining",
            "recent_surge",
        ],
    )

    assert beta["slope_points_per_month"] == -10.0
    assert beta["direction"] == "strong_improving"
    assert beta["half_rate_change_points"] == -30.0
    assert beta["recent_momentum_points"] == -30.0
    assert beta["damage_gross_cents"] == 210000
    assert beta["damage_credits_cents"] == 0
    assert beta["damage_net_cents"] == 210000
    assert beta["severity"] == {"minor": 0, "moderate": 21, "major": 0, "severe": 0}
    assert beta["claims"] == 0 and beta["recovery_percent"] is None
    assert beta["rank"] == 2
    assert_fields(
        beta,
        reasons=[
            "damage_rate_falling",
            "high_damage_rate",
            "repeat_damage",
            "no_claims",
            "share_losing",
            "recent_drop",
        ],
    )

    assert gamma["returns"] == 2 and gamma["damaged"] == 2
    assert gamma["damage_rate_percent"] == 100.0
    assert gamma["direction"] == "insufficient_data"
    assert gamma["returned_months"] == 1
    assert gamma["months"][1]["damage_rate_percent"] is None
    assert gamma["damage_gross_cents"] == 600000
    assert gamma["damage_net_cents"] == 600000
    assert gamma["max_gross_cents"] == 300000
    assert gamma["severity"] == {"minor": 0, "moderate": 0, "major": 0, "severe": 2}
    assert gamma["rank"] == 3
    assert_fields(
        gamma,
        reasons=[
            "blocked_customer",
            "high_damage_rate",
            "severe_damage",
            "no_claims",
            "share_losing",
            "sparse",
        ],
    )

    assert empty["direction"] == "no_returns" and empty["rank"] == 4
    assert empty["damage_rate_percent"] is None
    assert empty["slope_points_per_month"] is None
    assert empty["mean_gross_cents"] is None and empty["max_gross_cents"] is None
    assert empty["reasons"] == ["no_returns"]

    fleet = report["months"]
    assert month_field(fleet, "returns") == [22, 20, 20, 20, 20, 20]
    assert month_field(fleet, "damaged") == [9, 7, 7, 7, 7, 7]
    assert fleet[0]["damage_rate_percent"] == 40.91
    assert fleet[0]["damage_net_cents"] == 675000  # 20k-5k + 60k + 600k
    assert all(month_field(fleet, "complete"))
    totals = report["totals"]
    assert totals["returns"] == 122 and totals["damaged"] == 44 and totals["undamaged"] == 78
    assert totals["damage_rate_percent"] == 36.07
    assert totals["damage_gross_cents"] == 1230000
    assert totals["damage_credits_cents"] == 5000
    assert totals["damage_net_cents"] == 1225000
    assert totals["claims"] == 1 and totals["recovery_cents"] == 15000
    assert totals["unattributed_returns"] == 0
    assert totals["customers_with_damage"] == 3
    assert totals["blocked_customers_with_damage"] == 1
    assert totals["repeat_damage_customers"] == 2
    assert totals["fastest_worsening_customer"] == "ALPHA"
    assert totals["most_improving_customer"] == "BETA"
    assert totals["top_damage_customer"] == "ALPHA"
    assert totals["top_damage_share_percent"] == 47.73
    assert totals["damage_concentration_hhi"] == 4576.45
    assert_count_values(
        totals,
        "direction_counts",
        strong_worsening=1,
        strong_improving=1,
        insufficient_data=1,
        no_returns=1,
    )


def test_filters_limit_single_rows(world: Store) -> None:
    assert_customer_rate_filter_limit_single_rows(
        customer_damage_trend_report,
        customer_damage_trend,
        customer_damage_trend_rows,
        world,
        START,
        END,
        count_field="returns",
        bad_field="damaged",
        no_direction="no_returns",
        money_field="damage_net_cents",
        money_total=1225000,
    )


def test_partial_months(world: Store) -> None:
    assert_customer_rate_partial(customer_damage_trend_report, world, "damage_rate_percent")


def test_empty_store(store: Store) -> None:
    assert_empty_trend(
        customer_damage_trend_report,
        store,
        START,
        END,
        "customers",
        returns=0,
        damage_rate_percent=None,
        top_damage_customer=None,
        damage_concentration_hhi=None,
    )


def test_offset_equivalence(world: Store) -> None:
    assert_offset_same_totals(
        customer_damage_trend_report,
        world,
        START,
        END,
        "2026-01-01T02:00:00+02:00",
        "2026-07-01T02:00:00+02:00",
    )


def test_validation(world: Store) -> None:
    assert_trend_validation(
        customer_damage_trend_report,
        world,
        START,
        END,
        filters={"depot_code": "NOPE", "category_code": "NOPE", "customer_code": "NOPE"},
    )
