"""damage trend tests: every scope in one file.

Moved verbatim from the four scope tables (asset, customer, kit,
scoped); same checks, same hand-calculated expected numbers.  Shared
machinery lives in trend_table_support.
"""

from __future__ import annotations

from trend_table_support import (
    ASSET_END,
    ASSET_START,
    GEN_DAMAGED,
    JUL_END,
    JUL_START,
    REPORT,
    ROWS,
    SAW_DAMAGED,
    SEED,
    SINGLE,
    TREND_JUL_END_TEXT,
    TREND_START_TEXT,
    WORLD,
    AllTrue,
    Any,
    At,
    Bind,
    Callable,
    Case,
    F,
    ForeignRows,
    Helper,
    Is,
    Len,
    M,
    Metric,
    NotFoundError,
    Order,
    Path,
    Raises,
    Report,
    RowsSum,
    Single,
    Store,
    _call,
    _case_id,
    _Check,
    _Metric,
    _metric_cases,
    _TrendCase,
    assert_count_values,
    assert_customer_rate_filter_limit_single_rows,
    assert_customer_rate_partial,
    assert_empty_trend,
    assert_fields,
    assert_month_fields,
    assert_offset_same_totals,
    assert_partial_offset_totals,
    assert_rows_sum,
    assert_scoped_rate_filter_limit_single_rows,
    assert_trend_rows_refuse_foreign,
    assert_trend_unknown,
    assert_trend_validation,
    assert_trend_validation_seeded,
    assert_worsening_rate_entry,
    asset_cases,
    asset_damage_trend,
    asset_damage_trend_report,
    asset_damage_trend_rows,
    audit_count,
    by_code,
    category_damage_trend,
    category_damage_trend_report,
    category_damage_trend_rows,
    customer_damage_trend,
    customer_damage_trend_report,
    customer_damage_trend_rows,
    depot_damage_trend,
    depot_damage_trend_report,
    depot_damage_trend_rows,
    entry_codes,
    hire_span,
    insert_asset,
    insert_categories,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_returned_rental,
    insert_still_out_hire,
    kit_cases,
    kit_damage_trend,
    kit_damage_trend_report,
    kit_damage_trend_rows,
    month_field,
    pytest,
    read_only,
    run_asset_case,
    run_customer_case,
    run_kit_case,
    run_scoped_case,
    scoped,
    scoped_cases,
    seed_customer_rate_registry,
    seed_monthly_damage_hires,
    seed_scoped_damage_world,
    seed_trend_registry,
    trend_scopes,
)

# --- asset scope ---


def _seed_damage(store: Store) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER", "TOOL"),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "TOOL"), ("IDLE-1", "NORTH", "POWER")),
    )
    _north, _south, _tool, customer, gen, saw = (
        ids["NORTH"],
        ids["SOUTH"],
        ids["TOOL"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["SAW-1"],
    )
    first_gen_damage = seed_monthly_damage_hires(
        store,
        customer,
        gen,
        saw,
        first_damaged=GEN_DAMAGED,
        second_damaged=SAW_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    # A later credit against the first generator incident (March).
    insert_charge(store, first_gen_damage, "damage", -6000, "2026-08-01T00:00:00Z")
    # One generator hire still out at the window end, damage charged.
    insert_still_out_hire(store, customer, [gen])
    insert_charge(store, 900, "damage", 70000, "2026-06-19T00:00:00Z")
    store.connection.commit()


ASSET_METRICS: tuple[Metric, ...] = (
    Metric(
        "damage",
        _seed_damage,
        asset_damage_trend_report,
        asset_damage_trend,
        asset_damage_trend_rows,
        TREND_START_TEXT,
        TREND_JUL_END_TEXT,
        (
            Case(
                "worsening_and_improving_assets_exact",
                True,
                (
                    Report("report", read_only=True),
                    At("report"),
                    F(severe_net_cents=50000),
                    At("report.assets.GEN-1.months"),
                    M(damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]),
                    At("report.assets.GEN-1"),
                    F(returns=12, damaged=6, clean=6, damage_rate_percent=50.0),
                    F(slope_points_per_month=22.86, intercept_percent=(-7.14)),
                    F(direction="strong_worsening", first_half_rate_percent=16.67),
                    F(second_half_rate_percent=83.33, half_rate_change_points=66.67),
                    F(recent_momentum_points=66.67, peak_month="2026-05"),
                    F(peak_rate_percent=100.0, trough_month="2026-01", trough_rate_percent=0.0),
                    F(longest_damage_streak=4, longest_clean_streak=2, gross_cents=360000),
                    F(credits_cents=(-6000), net_cents=354000, charges=7),
                    F(average_net_per_damaged_cents=59000.0),
                    F(average_net_per_return_cents=29500.0, max_net_cents=60000, severe=6),
                    F(share_of_damaged_percent=50.0, share_of_net_percent=74.68, rank=1),
                    F(open_damaged=1, open_net_cents=70000),
                    At("report.assets.GEN-1.months.2"),
                    F(net_cents=54000),
                    At("report.assets.GEN-1"),
                    F(
                        reasons=[
                            "rate_worsening",
                            "high_damage_rate",
                            "severe_damage",
                            "credits_present",
                            "open_damage",
                        ]
                    ),
                    At("report.assets.SAW-1"),
                    F(slope_points_per_month=(-22.86), direction="strong_improvement"),
                    F(half_rate_change_points=(-66.67), gross_cents=120000, net_cents=120000),
                    F(credits_cents=0, severe=0, open_damaged=0),
                    F(reasons=["rate_improving", "high_damage_rate"]),
                    At("report.assets.IDLE-1"),
                    F(direction="no_returns", reasons=["no_returns"]),
                    Is("report.assets.IDLE-1.damage_rate_percent", None),
                    Is("report.assets.IDLE-1.average_net_per_damaged_cents", None),
                    F(share_of_net_percent=0.0),
                    Is("report.assets.IDLE-1.months.0.damage_rate_percent", None),
                    At("report.totals"),
                    F(returns=24, damaged=12, clean=12, damage_rate_percent=50.0),
                    F(gross_cents=480000, credits_cents=(-6000), net_cents=474000, severe=6),
                    F(open_damaged=1, open_net_cents=70000, fleet_direction="stable"),
                    F(fleet_slope_points_per_month=0.0, fastest_worsening_asset="GEN-1"),
                    F(highest_rate_asset="GEN-1"),
                    At("report.totals.direction_counts"),
                    F(strong_worsening=1, strong_improvement=1, no_returns=1),
                    At("report.months"),
                    M(damage_rate_percent=([50.0] * 6)),
                    AllTrue("report.months", "complete"),
                ),
            ),
            Case(
                "filters_limit_single_and_rows",
                True,
                (
                    Report("north", depot_code="NORTH"),
                    Order("north.assets", "asset_code", ["GEN-1", "IDLE-1"]),
                    At("north.totals"),
                    F(returns=12, damaged=6, net_cents=354000),
                    Report("tool", category_code="TOOL"),
                    Order("tool.assets", "asset_code", ["SAW-1"]),
                    Report("limited", limit=1),
                    Order("limited.assets", "asset_code", ["GEN-1"]),
                    At("limited.totals"),
                    F(damaged=12),
                    Single("SAW-1"),
                    At("single"),
                    F(rank=2, fleet_damaged=12),
                    Raises(
                        NotFoundError,
                        "asset_not_found",
                        SINGLE,
                        (WORLD, "NOPE-1", ASSET_START, ASSET_END),
                    ),
                    Bind("rows", ROWS, (_call(REPORT, WORLD, ASSET_START, ASSET_END),)),
                    Len("rows", 18),
                    RowsSum("damaged", 12),
                    RowsSum("net_cents", 474000),
                    At("rows.0"),
                    F(asset_code="GEN-1", label="2026-01"),
                    ForeignRows(),
                ),
            ),
            Case(
                "partial_months_and_offset_equivalence",
                True,
                (Helper(assert_partial_offset_totals, returns=8, damaged=4),),
            ),
            Case(
                "empty_store",
                False,
                (
                    Helper(
                        assert_empty_trend,
                        ("assets",),
                        returns=0,
                        damage_rate_percent=None,
                        fastest_worsening_asset=None,
                        highest_rate_asset=None,
                    ),
                ),
            ),
            Case(
                "validation",
                False,
                (Helper(assert_trend_validation_seeded, (SEED, "depot", "category")),),
            ),
        ),
    ),
)

_ASSET_CASES = asset_cases(ASSET_METRICS)


@pytest.mark.parametrize(
    "metric,case",
    _ASSET_CASES,
    ids=[f"{metric.name}-{case.name}" for metric, case in _ASSET_CASES],
)
def test_asset_trend_table(metric: Metric, case: Case, store: Store, tmp_path: Path) -> None:
    run_asset_case(metric, case, store, tmp_path)


# --- customer scope ---

# --- customer_damage: Customer damage trend: exact rates, slope, credits and claims. ---

_DAMAGE_ALPHA_DAMAGED = (1, 2, 3, 4, 5, 6)

_DAMAGE_BETA_DAMAGED = (6, 5, 4, 3, 2, 1)


def _damage_seed(store, _window):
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
        first_damaged=_DAMAGE_ALPHA_DAMAGED,
        second_damaged=_DAMAGE_BETA_DAMAGED,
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
    return store


def _damage_exact_trend(world, _tmp_path, window, _params):
    START, END = window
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


def _damage_filters_limit_single_rows(world, _tmp_path, window, _params):
    START, END = window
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


def _damage_partial_months(world, _tmp_path, _window, _params):
    assert_customer_rate_partial(customer_damage_trend_report, world, "damage_rate_percent")


def _damage_empty_store(store, _tmp_path, window, _params):
    START, END = window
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


def _damage_offset_equivalence(world, _tmp_path, window, _params):
    START, END = window
    assert_offset_same_totals(
        customer_damage_trend_report,
        world,
        START,
        END,
        "2026-01-01T02:00:00+02:00",
        "2026-07-01T02:00:00+02:00",
    )


def _damage_validation(world, _tmp_path, window, _params):
    START, END = window
    assert_trend_validation(
        customer_damage_trend_report,
        world,
        START,
        END,
        filters={"depot_code": "NOPE", "category_code": "NOPE", "customer_code": "NOPE"},
    )


CUSTOMER_CASES: list[_TrendCase] = [
    *_metric_cases(
        "customer_damage",
        _damage_seed,
        (TREND_START_TEXT, TREND_JUL_END_TEXT),
        [
            ("exact_trend", _damage_exact_trend),
            ("filters_limit_single_rows", _damage_filters_limit_single_rows),
            ("partial_months", _damage_partial_months),
            ("empty_store", _damage_empty_store, None),
            ("offset_equivalence", _damage_offset_equivalence),
            ("validation", _damage_validation),
        ],
    ),
]


@pytest.mark.parametrize("case", CUSTOMER_CASES, ids=_case_id)
def test_customer_trend_table(case: _TrendCase, store: Store, tmp_path: Path) -> None:
    run_customer_case(case, store, tmp_path)


# --- kit scope ---

# --- damage: Kit damage trend over calendar months, exact. ---


A_DAMAGED = (0, 0, 1, 1, 2, 2)


KIT_SAW_DAMAGED = (2, 2, 1, 1, 0, 0)


def seed_damage(store: Store) -> None:
    """KIT-A is GEN-1 + DRILL-1 hired whole; KIT-B is SAW-1 + DRILL-1.

    Two whole A hires a month, damaged on the A pattern at 600.00
    gross, and two saw-only hires a month, damaged on the mirror
    pattern at 200.00. B is touched by both through the drill, so
    it sees four returns and two damaged every month, never whole.
    The March A incident is credited 60.00 in August. Claims sit on
    the generator (200.00) and the drill (100.00). One whole A hire
    is still out at the window end with 700.00 damage charged.
    """
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("GEN-1", "NORTH", "POWER"), ("DRILL-1", "NORTH", "POWER"), ("SAW-1", "SOUTH", "POWER")),
        (("KIT-A", ("GEN-1", "DRILL-1")), ("KIT-B", ("SAW-1", "DRILL-1")), ("KIT-EMPTY", ())),
    )
    _north, _south, customer, gen, drill, saw = (
        ids["NORTH"],
        ids["SOUTH"],
        ids["CUST-1"],
        ids["GEN-1"],
        ids["DRILL-1"],
        ids["SAW-1"],
    )
    march_a = seed_monthly_damage_hires(
        store,
        customer,
        [gen, drill],
        saw,
        first_damaged=A_DAMAGED,
        second_damaged=KIT_SAW_DAMAGED,
        first_gross_cents=60000,
        second_gross_cents=20000,
    )
    insert_charge(store, march_a, "damage", -6000, "2026-08-01T00:00:00Z")
    for asset_id, claimed in ((gen, 20000), (drill, 10000)):
        store.connection.execute(
            "INSERT INTO claims(rental_id, asset_id, claimed_cents, created_at) "
            "VALUES (?, ?, ?, '2026-03-15T00:00:00Z')",
            (march_a, asset_id, claimed),
        )
    insert_still_out_hire(store, customer, [gen, drill])
    insert_charge(store, 900, "damage", 70000, "2026-06-25T00:00:00Z")
    store.connection.commit()


def _kit_damage_worsening_kit_and_shared_component_exact(store: Store, tmp_path: Path) -> None:
    with read_only(store):
        report = kit_damage_trend_report(store, JUL_START, JUL_END)
    entries = by_code(report["kits"], "kit_code")
    kit_a, kit_b, empty = entries["KIT-A"], entries["KIT-B"], entries["KIT-EMPTY"]

    assert_month_fields(kit_a["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0])
    assert kit_a["returns"] == 12 and kit_a["damaged"] == 6 and kit_a["undamaged"] == 6
    assert kit_a["whole_returns"] == 12 and kit_a["partial_returns"] == 0
    assert kit_a["whole_damaged"] == 6 and kit_a["partial_damaged"] == 0
    assert kit_a["damage_rate_percent"] == 50.0
    assert kit_a["slope_points_per_month"] == 22.86
    assert kit_a["intercept_percent"] == -7.14
    assert kit_a["direction"] == "strong_worsening"
    assert kit_a["first_half_rate_percent"] == 16.67
    assert kit_a["second_half_rate_percent"] == 83.33
    assert kit_a["half_rate_change_points"] == 66.67
    assert kit_a["recent_momentum_points"] == 66.67
    assert kit_a["peak_month"] == "2026-05" and kit_a["trough_month"] == "2026-01"
    assert kit_a["longest_damage_streak"] == 4 and kit_a["longest_clean_streak"] == 2
    # Six damaged whole hires at 600.00, March credited 60.00 later.
    assert kit_a["charges"] == 7
    assert kit_a["gross_cents"] == 360000 and kit_a["credits_cents"] == -6000
    assert kit_a["net_cents"] == 354000
    assert kit_a["mean_gross_cents"] == 60000 and kit_a["max_gross_cents"] == 60000
    assert kit_a["max_net_cents"] == 60000 and kit_a["severe"] == 6
    assert kit_a["claims"] == 2 and kit_a["claimed_cents"] == 30000
    assert kit_a["open_damaged"] == 1 and kit_a["open_net_cents"] == 70000
    assert_fields(
        kit_a,
        reasons=[
            "rate_worsening",
            "high_damage_rate",
            "severe_damage",
            "credits_present",
            "open_damage",
        ],
    )

    # B sees both hire streams through the drill: flat half damaged,
    # collecting the drill's 300.00 share of each A incident.
    assert kit_b["returns"] == 24 and kit_b["damaged"] == 12
    assert kit_b["whole_returns"] == 0 and kit_b["partial_returns"] == 24
    assert kit_b["whole_damaged"] == 0 and kit_b["partial_damaged"] == 12
    assert month_field(kit_b["months"], "damage_rate_percent") == [50.0] * 6
    assert kit_b["slope_points_per_month"] == 0.0 and kit_b["direction"] == "stable"
    assert kit_b["charges"] == 13
    assert kit_b["gross_cents"] == 300000 and kit_b["credits_cents"] == -3000
    assert kit_b["net_cents"] == 297000
    assert kit_b["mean_gross_cents"] == 25000 and kit_b["max_gross_cents"] == 30000
    assert kit_b["severe"] == 0
    assert kit_b["claims"] == 1 and kit_b["claimed_cents"] == 10000
    assert kit_b["share_of_damaged_percent"] == 66.67 and kit_b["rank"] == 1
    assert kit_b["open_damaged"] == 1 and kit_b["open_net_cents"] == 35000
    assert kit_b["reasons"] == ["high_damage_rate", "credits_present", "never_whole", "open_damage"]
    assert kit_a["rank"] == 2 and kit_a["share_of_damaged_percent"] == 33.33

    assert empty["direction"] == "no_returns"
    assert empty["reasons"] == ["no_returns", "empty"]
    assert empty["damage_rate_percent"] is None and empty["mean_gross_cents"] is None
    assert empty["months"][0]["damage_rate_percent"] is None

    totals = report["totals"]
    assert totals["returns"] == 36 and totals["distinct_returns"] == 24
    assert totals["damaged"] == 18 and totals["distinct_damaged"] == 12
    assert totals["damage_rate_percent"] == 50.0
    assert totals["charges"] == 20
    assert totals["gross_cents"] == 660000 and totals["credits_cents"] == -9000
    assert totals["net_cents"] == 651000 and totals["severe"] == 6
    assert totals["claims"] == 3 and totals["claimed_cents"] == 40000
    assert totals["open_damaged"] == 2 and totals["distinct_open_damaged"] == 1
    assert totals["open_net_cents"] == 105000
    assert totals["fleet_direction"] == "strong_worsening"
    assert totals["fleet_slope_points_per_month"] == 7.62
    assert totals["fastest_worsening_kit"] == "KIT-A"
    assert totals["highest_rate_kit"] == "KIT-B"
    assert_count_values(totals, "direction_counts", strong_worsening=1, stable=1, no_returns=1)
    assert month_field(report["months"], "returns") == [6] * 6
    assert month_field(report["months"], "distinct_returns") == [4] * 6
    assert month_field(report["months"], "damaged") == [2, 2, 3, 3, 4, 4]
    assert all(month_field(report["months"], "complete"))


def _kit_damage_filter_limit_single_and_rows(store: Store, tmp_path: Path) -> None:
    only = kit_damage_trend_report(store, JUL_START, JUL_END, kit_code="KIT-A")
    assert entry_codes(only, "kits", "kit_code") == ["KIT-A"]
    assert only["kits"][0]["rank"] == 2
    assert only["totals"]["returns"] == 36 and only["totals"]["damaged"] == 18
    limited = kit_damage_trend_report(store, JUL_START, JUL_END, limit=1)
    assert entry_codes(limited, "kits", "kit_code") == ["KIT-B"]
    assert limited["totals"]["damaged"] == 18

    single = kit_damage_trend(store, "KIT-A", JUL_START, JUL_END)
    assert single["rank"] == 2 and single["fleet_damaged"] == 18
    assert_trend_unknown(
        store,
        JUL_START,
        JUL_END,
        "NOPE",
        single=kit_damage_trend,
        entity="kit",
        report=kit_damage_trend_report,
        filters=("kit",),
    )

    rows = kit_damage_trend_rows(kit_damage_trend_report(store, JUL_START, JUL_END))
    assert len(rows) == 18
    assert_rows_sum(rows, "damaged", 18)
    assert_rows_sum(rows, "net_cents", 651000)
    assert rows[0]["kit_code"] == "KIT-B" and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(kit_damage_trend_rows, "kits", "kit_code", "X")


def _kit_damage_odd_cent_split_fully_credited_and_retired_component(
    store: Store, tmp_path: Path
) -> None:
    ids = seed_trend_registry(
        store,
        ("NORTH", "SOUTH"),
        ("POWER",),
        ("CUST-1",),
        (("AAA-1", "NORTH", "POWER"), ("BBB-1", "SOUTH", "POWER", "retired")),
        (("KIT-X", ("AAA-1", "BBB-1")),),
    )
    customer, first, second = ids["CUST-1"], ids["AAA-1"], ids["BBB-1"]
    # Whole hire damaged 100.01 in February, credited in full later:
    # the incident still counts, net exactly zero.
    hire_span(
        store, 1, customer, [second, first], "2026-02-08T00:00:00Z", "2026-02-10T00:00:00Z", 100000
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -10001, "2026-05-01T00:00:00Z")
    hire_span(store, 2, customer, [first], "2026-03-08T00:00:00Z", "2026-03-10T00:00:00Z", 50000)
    store.connection.commit()

    report = kit_damage_trend_report(store, JUL_START, "2026-04-01T00:00:00Z")
    kit = by_code(report["kits"], "kit_code")["KIT-X"]
    assert kit["returns"] == 2 and kit["damaged"] == 1 and kit["undamaged"] == 1
    assert kit["whole_returns"] == 1 and kit["partial_returns"] == 1
    assert kit["whole_damaged"] == 1 and kit["partial_damaged"] == 0
    assert kit["charges"] == 2
    assert kit["gross_cents"] == 10001 and kit["credits_cents"] == -10001
    assert kit["net_cents"] == 0 and kit["mean_gross_cents"] == 10001
    assert kit["direction"] == "insufficient_data"
    assert kit["unrentable_components"] == 1
    assert_fields(
        kit, reasons=["credits_present", "fully_credited", "no_claims", "unrentable_component"]
    )
    assert report["totals"]["distinct_returns"] == 2
    assert report["totals"]["net_cents"] == 0
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None


def _kit_damage_partial_months_and_offset_equivalence(store: Store, tmp_path: Path) -> None:
    # February and early-March returns, kit-attributed: A 4 returns
    # 1 damaged, B 8 returns 4 damaged; distinct rentals 8, damaged 4.
    assert_partial_offset_totals(
        kit_damage_trend_report,
        store,
        JUL_START,
        JUL_END,
        returns=12,
        damaged=5,
        distinct_returns=8,
        distinct_damaged=4,
    )


def _kit_damage_empty_store(store: Store, tmp_path: Path) -> None:
    assert_empty_trend(
        kit_damage_trend_report,
        store,
        JUL_START,
        JUL_END,
        "kits",
        returns=0,
        damage_rate_percent=None,
        fastest_worsening_kit=None,
        highest_rate_kit=None,
    )


def _kit_damage_validation(store: Store, tmp_path: Path) -> None:
    assert_trend_validation(kit_damage_trend_report, store, JUL_START, JUL_END)


KIT_METRIC = (
    "damage",
    seed_damage,
    (
        (True, _kit_damage_worsening_kit_and_shared_component_exact),
        (True, _kit_damage_filter_limit_single_and_rows),
        (False, _kit_damage_odd_cent_split_fully_credited_and_retired_component),
        (True, _kit_damage_partial_months_and_offset_equivalence),
        (False, _kit_damage_empty_store),
        (False, _kit_damage_validation),
    ),
)

_KIT_CASES = kit_cases(KIT_METRIC)


@pytest.mark.parametrize(
    "metric,phase,seed,seeded,check",
    _KIT_CASES,
    ids=[f"{metric}-{phase}" for metric, phase, _seed, _seeded, _check in _KIT_CASES],
)
def test_kit_trend_table(
    store: Store,
    tmp_path: Path,
    metric: str,
    phase: str,
    seed: Callable[[Store], None],
    seeded: bool,
    check: Callable[[Store, Path], None],
) -> None:
    del metric, phase
    run_kit_case(store, tmp_path, seed, seeded, check)


# --- scoped (category/depot) scope ---

# --- damage --------------------------------------------------------------
# Category and depot damage trend over calendar months, exact.
#
# One parametrized suite per scope; the seeded world and every expected
# number are the ones the two single-scope suites asserted.

DAMAGE_START = "2026-01-01T00:00:00Z"

DAMAGE_END = "2026-07-01T00:00:00Z"

DAMAGE_POWER_DAMAGED = (0, 0, 1, 1, 2, 2)

DAMAGE_TOOL_DAMAGED = (2, 2, 1, 1, 0, 0)

DAMAGE_NORTH_DAMAGED = (0, 0, 1, 1, 2, 2)

DAMAGE_SOUTH_DAMAGED = (2, 2, 1, 1, 0, 0)

DAMAGE_SCOPES = trend_scopes(
    (category_damage_trend_report, category_damage_trend, category_damage_trend_rows),
    (depot_damage_trend_report, depot_damage_trend, depot_damage_trend_rows),
)


def _damage_seed_world(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_damage_world(store, scope["name"])


def _check_damage_worsening_and_improving_scoped_exact(store: Store, scope: dict[str, Any]) -> None:
    _damage_seed_world(store, scope)
    before = audit_count(store)
    report = scope["report"](store, DAMAGE_START, DAMAGE_END)
    assert audit_count(store) == before
    assert report["severe_net_cents"] == 50000
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        first, second, empty = entries["POWER"], entries["TOOL"], entries["EMPTY"]

        assert first["assets"] == 2 and first["rentable_assets"] == 2
        assert_month_fields(
            first["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
        )
        assert first["returns"] == 12 and first["lines"] == 12 and first["damaged"] == 6
        assert first["clean"] == 6 and first["damage_rate_percent"] == 50.0
    else:
        first, second = entries["NORTH"], entries["SOUTH"]
        east, west = entries["EAST"], entries["WEST"]

        assert_month_fields(
            first["months"], damage_rate_percent=[0.0, 0.0, 50.0, 50.0, 100.0, 100.0]
        )
        assert month_field(first["months"], "net_cents") == [0, 0, 54000, 60000, 120000, 120000]
        assert first["returns"] == 12 and first["damaged"] == 6 and first["clean"] == 6
        assert first["damage_rate_percent"] == 50.0
    assert_worsening_rate_entry(first)
    assert first["longest_damage_streak"] == 4 and first["longest_clean_streak"] == 2
    if scope["name"] == "category":
        assert first["charges"] == 7
        assert first["gross_cents"] == 360000 and first["credits_cents"] == -6000
        assert first["net_cents"] == 354000
    else:
        assert first["charges"] == 7 and first["gross_cents"] == 360000
        assert first["credits_cents"] == -6000 and first["net_cents"] == 354000
    assert first["average_net_per_damaged_cents"] == 59000
    assert first["average_net_per_return_cents"] == 29500
    assert first["max_net_cents"] == 60000 and first["severe"] == 6
    assert first["share_of_damaged_percent"] == 50.0
    if scope["name"] == "category":
        assert first["share_of_net_percent"] == 74.68
        assert first["rank"] == 1
    else:
        assert first["share_of_net_percent"] == 74.68 and first["rank"] == 1
        assert first["fleet_assets"] == 2 and first["rentable_assets"] == 2
        assert first["assets"] == 1 and first["lines"] == 12 and first["customers"] == 1
    assert first["open_damaged"] == 1 and first["open_net_cents"] == 70000
    assert_fields(
        first,
        reasons=[
            "rate_worsening",
            "high_damage_rate",
            "severe_damage",
            "credits_present",
            "open_damage",
        ],
    )
    if scope["name"] == "category":
        assert second["assets"] == 1 and second["slope_points_per_month"] == -22.86
    else:
        assert second["slope_points_per_month"] == -22.86
    assert second["direction"] == "strong_improvement"
    assert second["half_rate_change_points"] == -66.67
    if scope["name"] == "category":
        assert second["charges"] == 6
        assert second["gross_cents"] == 120000 and second["credits_cents"] == 0
        assert second["net_cents"] == 120000 and second["severe"] == 0
        assert second["share_of_net_percent"] == 25.32
        assert second["open_damaged"] == 0
    else:
        assert second["charges"] == 6 and second["gross_cents"] == 120000
        assert second["credits_cents"] == 0 and second["net_cents"] == 120000
        assert second["average_net_per_damaged_cents"] == 20000
        assert second["share_of_net_percent"] == 25.32 and second["severe"] == 0
        assert second["open_damaged"] == 0 and second["rank"] == 2
    assert second["reasons"] == ["rate_improving", "high_damage_rate"]
    if scope["name"] == "category":
        assert empty["assets"] == 0 and empty["rentable_assets"] == 0
        assert empty["direction"] == "no_returns"
        assert empty["reasons"] == ["no_returns", "empty"]
        assert empty["damage_rate_percent"] is None
        assert empty["average_net_per_damaged_cents"] is None
        assert empty["months"][0]["damage_rate_percent"] is None
        assert empty["rank"] == 3
    else:
        assert east["active"] is False and east["direction"] == "no_returns"
        assert east["reasons"] == ["inactive_depot", "no_returns", "no_rentable_assets"]
        assert east["damage_rate_percent"] is None
        assert east["average_net_per_damaged_cents"] is None
        assert east["months"][0]["damage_rate_percent"] is None
        assert west["fleet_assets"] == 1 and west["rentable_assets"] == 0
        assert west["reasons"] == ["no_returns", "no_rentable_assets"]

    totals = report["totals"]
    if scope["name"] == "category":
        assert totals["returns"] == 24 and totals["attributed_returns"] == 24
        assert totals["unattributed_returns"] == 0 and totals["lines"] == 24
        assert totals["damaged"] == 12 and totals["attributed_damaged"] == 12
        assert totals["clean"] == 12 and totals["damage_rate_percent"] == 50.0
        assert totals["charges"] == 13 and totals["attributed_charges"] == 13
        assert totals["gross_cents"] == 480000 and totals["gross_share_cents"] == 480000
        assert totals["credits_cents"] == -6000 and totals["credits_share_cents"] == -6000
        assert totals["net_cents"] == 474000 and totals["net_share_cents"] == 474000
        assert totals["severe"] == 6 and totals["attributed_severe"] == 6
        assert totals["open_damaged"] == 1 and totals["attributed_open_damaged"] == 1
        assert totals["open_net_cents"] == 70000 and totals["open_net_share_cents"] == 70000
    else:
        assert totals["returns"] == 24 and totals["damaged"] == 12 and totals["clean"] == 12
        assert totals["damage_rate_percent"] == 50.0
        assert totals["charges"] == 13 and totals["gross_cents"] == 480000
        assert totals["credits_cents"] == -6000 and totals["net_cents"] == 474000
        assert totals["severe"] == 6
        assert totals["open_damaged"] == 1 and totals["open_net_cents"] == 70000
        assert totals[scope["entries"]] == 4 and totals["active_depots"] == 3
        assert totals["depots_with_damage"] == 2 and totals["unattributed_returns"] == 0
    assert totals["fleet_direction"] == "stable"
    assert totals["fleet_slope_points_per_month"] == 0.0
    if scope["name"] == "category":
        assert totals["fastest_worsening_category"] == "POWER"
        assert totals["highest_rate_category"] == "POWER"
        assert totals[scope["entries"]] == 3 and totals["categories_with_damage"] == 2
    else:
        assert totals["fastest_worsening_depot"] == "NORTH"
        assert totals["highest_rate_depot"] == "NORTH"
    assert_count_values(
        totals,
        "direction_counts",
        strong_worsening=1,
        strong_improvement=1,
        no_returns=scoped(scope, 1, 2),
    )
    assert month_field(report["months"], "damage_rate_percent") == [50.0] * 6
    if scope["name"] == "depot":
        assert_month_fields(
            report["months"], net_cents=[40000, 40000, 74000, 80000, 120000, 120000]
        )
    assert all(month_field(report["months"], "complete"))


def _check_damage_scoped_filter_limit_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    _damage_seed_world(store, scope)
    assert_scoped_rate_filter_limit_single_rows(
        store,
        scope,
        DAMAGE_START,
        DAMAGE_END,
        count_field="returns",
        bad_field="damaged",
        no_direction="no_returns",
        reasons=True,
        money_field="net_cents",
        money_total=474000,
        branch_totals={
            "category": {"open_damaged": 1},
            "depot": {"net_cents": 354000, "open_damaged": 1},
        },
    )


def _check_damage_cross_scoped_split_and_unattributed(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        first, second = insert_categories(store, "POWER", "TOOL")
    else:
        first, second = insert_depots(store, "NORTH", "SOUTH")
        power, tool = insert_categories(store, "POWER", "TOOL")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        # AAA is POWER at SOUTH, BBB is TOOL at NORTH: the odd cents of
        # the house split land on the first line by depot, BBB.
        aaa = insert_asset(store, "AAA-1", south, first)
        bbb = insert_asset(store, "BBB-1", north, second)
        insert_returned_rental(
            store,
            1,
            customer,
            [aaa, bbb],
            checked_out_at="2026-02-08T00:00:00Z",
            due_at="2026-02-10T00:00:00Z",
            deposit_held_cents=100000,
        )
    else:
        gen = insert_asset(store, "GEN-1", first, power)
        saw = insert_asset(store, "SAW-1", second, tool)
        # Cross-depot hire back in February, damaged: counted once, in
        # full, at the first line's depot (NORTH before SOUTH).
        insert_returned_rental(
            store,
            1,
            customer,
            [saw, gen],
            checked_out_at="2026-02-08T00:00:00Z",
            due_at="2026-02-10T00:00:00Z",
            deposit_held_cents=100000,
        )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    if scope["name"] == "category":
        insert_charge(store, 1, "damage", -1001, "2026-02-20T00:00:00Z")
        for rental_id, asset in ((2, aaa), (3, bbb)):
            insert_returned_rental(
                store,
                rental_id,
                customer,
                [asset],
                checked_out_at="2026-03-08T00:00:00Z",
                due_at="2026-03-10T00:00:00Z",
                deposit_held_cents=50000,
            )
            # A line-less returned rental with its own damage charge.
        store.connection.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (4, ?, '2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', "
            "'fulfilled', '2026-02-01T00:00:00Z')",
            (customer,),
        )
        store.connection.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (4, 4, "
            "'2026-02-08T00:00:00Z', '2026-02-10T00:00:00Z', '2026-02-10T00:00:00Z', "
            "'returned', 0, '2026-02-08T00:00:00Z')"
        )
        insert_charge(store, 4, "damage", 777, "2026-02-10T00:00:00Z")
    else:
        insert_charge(store, 1, "damage", -1001, "2026-02-12T00:00:00Z")
        # Line-less rental back in March, damaged: unattributed.
        store.connection.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (2, ?, '2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', "
            "'fulfilled', '2026-03-01T00:00:00Z')",
            (customer,),
        )
        store.connection.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, deposit_held_cents, created_at) VALUES (2, 2, "
            "'2026-03-08T00:00:00Z', '2026-03-10T00:00:00Z', '2026-03-10T00:00:00Z', "
            "'returned', 0, '2026-03-08T00:00:00Z')"
        )
        insert_charge(store, 2, "damage", 777, "2026-03-10T00:00:00Z")
        # Saw back in April, damage fully credited: still a damaged return.
        insert_returned_rental(
            store,
            3,
            customer,
            [saw],
            checked_out_at="2026-04-08T00:00:00Z",
            due_at="2026-04-10T00:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 3, "damage", 5000, "2026-04-10T00:00:00Z")
        insert_charge(store, 3, "damage", -5000, "2026-04-11T00:00:00Z")
    store.connection.commit()
    report = scope["report"](
        store, DAMAGE_START, scoped(scope, "2026-04-01T00:00:00Z", "2026-05-01T00:00:00Z")
    )
    entries = by_code(report[scope["entries"]], scope["code"])
    if scope["name"] == "category":
        power_entry, tool_entry = entries["POWER"], entries["TOOL"]
        assert power_entry["returns"] == 2 and power_entry["lines"] == 2
        assert power_entry["damaged"] == 1 and power_entry["charges"] == 2
        assert power_entry["gross_cents"] == 5000 and power_entry["credits_cents"] == -500
        assert power_entry["net_cents"] == 4500 and power_entry["max_net_cents"] == 4500
        assert power_entry["direction"] == "insufficient_data"
        assert tool_entry["returns"] == 2 and tool_entry["damaged"] == 1
        assert tool_entry["gross_cents"] == 5001 and tool_entry["credits_cents"] == -501
        assert tool_entry["net_cents"] == 4500

        totals = report["totals"]
        # The shared hire is one fleet return, one per category.
        assert totals["returns"] == 4 and totals["attributed_returns"] == 4
        assert totals["damaged"] == 2 and totals["attributed_damaged"] == 2
        assert totals["unattributed_returns"] == 1 and totals["unattributed_damaged"] == 1
        assert totals["unattributed_net_cents"] == 777
        assert totals["charges"] == 3 and totals["attributed_charges"] == 4
        assert totals["gross_cents"] == 10778 and totals["gross_share_cents"] == 10001
        assert totals["credits_cents"] == -1001 and totals["credits_share_cents"] == -1001
        assert totals["net_cents"] == 9777 and totals["net_share_cents"] == 9000
        assert totals["net_share_cents"] + totals["unattributed_net_cents"] == 9777
    else:
        north_entry, south_entry = entries["NORTH"], entries["SOUTH"]
        unattributed = entries["unattributed"]
        assert north_entry["returns"] == 1 and north_entry["damaged"] == 1
        assert north_entry["charges"] == 2 and north_entry["gross_cents"] == 10001
        assert north_entry["credits_cents"] == -1001 and north_entry["net_cents"] == 9000
        assert north_entry["lines"] == 2 and north_entry["assets"] == 2
        assert north_entry["direction"] == "insufficient_data"
        assert south_entry["returns"] == 1 and south_entry["damaged"] == 1
        assert south_entry["net_cents"] == 0
        assert "fully_credited" in south_entry["reasons"]
        assert unattributed["returns"] == 1 and unattributed["damaged"] == 1
        assert unattributed["net_cents"] == 777 and unattributed["lines"] == 0
        assert "no_rentable_assets" not in unattributed["reasons"]
        assert report["totals"]["returns"] == 3 and report["totals"]["damaged"] == 3
        assert report["totals"]["gross_cents"] == 15778
        assert report["totals"]["credits_cents"] == -6001
        assert report["totals"]["net_cents"] == 9777
        assert report["totals"]["unattributed_returns"] == 1
        assert report["totals"][scope["entries"]] == 2
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None
    if scope["name"] == "category":
        assert report["months"][1]["unattributed_returns"] == 1


def _check_damage_partial_months_and_offset_equivalence(
    store: Store, scope: dict[str, Any]
) -> None:
    _damage_seed_world(store, scope)
    # February and early-March returns: first damaged 0+1, second 2+1, of eight.
    assert_partial_offset_totals(
        scope["report"], store, DAMAGE_START, DAMAGE_END, returns=8, damaged=4
    )


def _check_damage_empty_store(store: Store, scope: dict[str, Any]) -> None:
    assert_empty_trend(
        scope["report"],
        store,
        DAMAGE_START,
        DAMAGE_END,
        scope["entries"],
        returns=0,
        damage_rate_percent=None,
        **{f"fastest_worsening_{scope['name']}": None, f"highest_rate_{scope['name']}": None},
    )


def _check_damage_validation(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "depot":
        _damage_seed_world(store, scope)
    assert_trend_validation(
        scope["report"], store, DAMAGE_START, DAMAGE_END, filters={scope["cross_code"]: "NOPE"}
    )


SCOPED_METRIC = _Metric(
    "damage",
    DAMAGE_SCOPES,
    None,
    None,
    (
        _Check(
            "worsening_and_improving_scoped_exact",
            _check_damage_worsening_and_improving_scoped_exact,
        ),
        _Check(
            "scoped_filter_limit_single_and_rows",
            _check_damage_scoped_filter_limit_single_and_rows,
        ),
        _Check(
            "cross_scoped_split_and_unattributed",
            _check_damage_cross_scoped_split_and_unattributed,
        ),
        _Check(
            "partial_months_and_offset_equivalence",
            _check_damage_partial_months_and_offset_equivalence,
        ),
        _Check("empty_store", _check_damage_empty_store),
        _Check("validation", _check_damage_validation),
    ),
)


@pytest.mark.parametrize("metric,scope_name,check,extra", scoped_cases(SCOPED_METRIC))
def test_scoped_trend_table(
    metric: _Metric,
    scope_name: str,
    check: _Check,
    extra: tuple[Any, ...],
    store: Store,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_scoped_case(metric, scope_name, check, extra, store, tmp_path, capsys)


# --- asset scope, special case outside the table ---


# Special (damage): own shared hire with a full credit, not the shared world.
def test_shared_hire_splits_by_depot_then_asset_and_fully_credited(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    # AAA is homed south, BBB north: the remainder lands on BBB,
    # first by depot then asset code, not first by asset code.
    first = insert_asset(store, "AAA-1", south, category)
    second = insert_asset(store, "BBB-1", north, category)
    third = insert_asset(store, "CCC-1", north, category)
    hire_span(
        store, 1, customer, [first, second], "2026-02-08T00:00:00Z", "2026-02-10T00:00:00Z", 100000
    )
    insert_charge(store, 1, "damage", 10001, "2026-02-10T00:00:00Z")
    insert_charge(store, 1, "damage", -1001, "2026-02-12T00:00:00Z")
    # CCC damaged in March, then credited in full.
    hire_span(store, 2, customer, [third], "2026-03-08T00:00:00Z", "2026-03-10T00:00:00Z", 50000)
    insert_charge(store, 2, "damage", 5000, "2026-03-10T00:00:00Z")
    insert_charge(store, 2, "damage", -5000, "2026-03-15T00:00:00Z")
    store.connection.commit()

    report = asset_damage_trend_report(store, TREND_START_TEXT, "2026-04-01T00:00:00Z")
    entries = by_code(report["assets"], "asset_code")
    aaa, bbb, ccc = entries["AAA-1"], entries["BBB-1"], entries["CCC-1"]
    assert aaa["gross_cents"] == 5000 and aaa["credits_cents"] == -500
    assert aaa["net_cents"] == 4500 and aaa["damaged"] == 1
    assert bbb["gross_cents"] == 5001 and bbb["credits_cents"] == -501
    assert bbb["net_cents"] == 4500 and bbb["damaged"] == 1
    assert aaa["direction"] == "insufficient_data"
    assert ccc["damaged"] == 1 and ccc["net_cents"] == 0
    assert ccc["reasons"] == ["fully_credited"]
    assert report["totals"]["returns"] == 3 and report["totals"]["damaged"] == 3
    assert report["totals"]["net_cents"] == 9000
    assert report["months"][0]["returns"] == 0
    assert report["months"][0]["damage_rate_percent"] is None
