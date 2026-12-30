"""Customer damage trend: exact rates, slope, credits and claims."""

from __future__ import annotations

from conftest import (
    assert_trend_validation,
    audit_count,
    by_code,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_returned_rental,
    insert_still_out_hire,
    month_field,
    raises_code,
    seed_monthly_damage_hires,
)
from kitward.customer_damage_trend import (
    customer_damage_trend,
    customer_damage_trend_report,
    customer_damage_trend_rows,
)
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store

START = "2026-01-01T00:00:00Z"
END = "2026-07-01T00:00:00Z"
ALPHA_DAMAGED = (1, 2, 3, 4, 5, 6)
BETA_DAMAGED = (6, 5, 4, 3, 2, 1)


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
        insert_returned_rental(
            store,
            rental_id,
            gamma,
            [gen],
            checked_out_at="2026-01-08T00:00:00Z",
            due_at="2026-01-10T00:00:00Z",
            deposit_held_cents=50000,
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


def test_exact_trend(store: Store) -> None:
    _seed(store)
    before = audit_count(store)
    report = customer_damage_trend_report(store, START, END)
    assert audit_count(store) == before  # read-only
    entries = by_code(report["customers"], "customer_code")
    alpha, beta, gamma, empty = (entries[code] for code in ("ALPHA", "BETA", "GAMMA", "EMPTY"))

    assert month_field(alpha["months"], "damage_rate_percent") == [
        10.0,
        20.0,
        30.0,
        40.0,
        50.0,
        60.0,
    ]
    assert alpha["returns"] == 60 and alpha["damaged"] == 21 and alpha["undamaged"] == 39
    assert alpha["damage_rate_percent"] == 35.0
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
    assert alpha["reasons"] == [
        "damage_rate_rising",
        "high_damage_rate",
        "repeat_damage",
        "credits_present",
        "share_gaining",
        "recent_surge",
    ]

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
    assert beta["reasons"] == [
        "damage_rate_falling",
        "high_damage_rate",
        "repeat_damage",
        "no_claims",
        "share_losing",
        "recent_drop",
    ]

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
    assert gamma["reasons"] == [
        "blocked_customer",
        "high_damage_rate",
        "severe_damage",
        "no_claims",
        "share_losing",
        "sparse",
    ]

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
    assert totals["direction_counts"]["strong_worsening"] == 1
    assert totals["direction_counts"]["strong_improving"] == 1
    assert totals["direction_counts"]["insufficient_data"] == 1
    assert totals["direction_counts"]["no_returns"] == 1


def test_filters_limit_single_rows(store: Store) -> None:
    _seed(store)
    north = customer_damage_trend_report(store, START, END, depot_code="NORTH")
    assert north["totals"]["returns"] == 62 and north["totals"]["damaged"] == 23
    assert by_code(north["customers"], "customer_code")["BETA"]["direction"] == "no_returns"
    lift = customer_damage_trend_report(store, START, END, category_code="LIFT")
    assert lift["totals"]["returns"] == 60 and lift["totals"]["damaged"] == 21

    limited = customer_damage_trend_report(store, START, END, limit=2)
    assert [e["customer_code"] for e in limited["customers"]] == ["ALPHA", "BETA"]
    assert limited["totals"]["damaged"] == 44

    single = customer_damage_trend(store, "BETA", START, END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 44
    assert single["direction"] == "strong_improving"
    with raises_code(NotFoundError, "customer_not_found"):
        customer_damage_trend(store, "NOPE", START, END)

    rows = customer_damage_trend_rows(customer_damage_trend_report(store, START, END))
    assert len(rows) == 24
    assert sum(row["returns"] for row in rows) == 122
    assert sum(row["damaged"] for row in rows) == 44
    assert sum(row["damage_net_cents"] for row in rows) == 1225000
    with raises_code(ValidationError, "bad_report"):
        customer_damage_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_damage_trend_rows({"customers": [{"customer_code": "X"}]})


def test_partial_months(store: Store) -> None:
    _seed(store)
    report = customer_damage_trend_report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert month_field(report["months"], "complete") == [False, True, False]
    # January returns landed on the 10th, before the window.
    assert month_field(report["months"], "returns") == [0, 20, 20]
    assert report["months"][0]["damage_rate_percent"] is None


def test_empty_store(store: Store) -> None:
    report = customer_damage_trend_report(store, START, END)
    assert report["customers"] == []
    assert report["totals"]["returns"] == 0
    assert report["totals"]["damage_rate_percent"] is None
    assert report["totals"]["top_damage_customer"] is None
    assert report["totals"]["damage_concentration_hhi"] is None


def test_offset_equivalence(store: Store) -> None:
    _seed(store)
    utc = customer_damage_trend_report(store, START, END)
    offset = customer_damage_trend_report(
        store, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert offset["totals"] == utc["totals"]
    assert offset["starts_at"] == utc["starts_at"]


def test_validation(store: Store) -> None:
    _seed(store)
    assert_trend_validation(customer_damage_trend_report, store, START, END)
    for kwargs, code in (
        ({"depot_code": "NOPE"}, "depot_not_found"),
        ({"category_code": "NOPE"}, "category_not_found"),
        ({"customer_code": "NOPE"}, "customer_not_found"),
    ):
        with raises_code(NotFoundError, code):
            customer_damage_trend_report(store, START, END, **kwargs)
