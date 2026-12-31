"""revenue trend tests: every scope in one file.

Moved verbatim from the four scope tables (asset, customer, kit,
scoped); same checks, same hand-calculated expected numbers.  Shared
machinery lives in trend_table_support.
"""

from __future__ import annotations

from trend_table_support import (
    ASSET_END,
    ASSET_START,
    MAY_END,
    MAY_START,
    REPORT,
    ROWS,
    SINGLE,
    TREND_JUL_END,
    TREND_MAY_END,
    TREND_START,
    UTC,
    WORLD,
    AllTrue,
    Any,
    At,
    Bind,
    Call,
    Callable,
    Case,
    DirectionCounts,
    EmptyReport,
    F,
    ForeignRows,
    Helper,
    Is,
    Len,
    M,
    Metric,
    NotFoundError,
    OffsetlessTz,
    Order,
    Path,
    Raises,
    Report,
    SingleCheck,
    Store,
    SumEq,
    SumPathsEq,
    ValidationError,
    _call,
    _case_id,
    _Check,
    _kit_hire,
    _Metric,
    _metric_cases,
    _month,
    _path,
    _revenue_rental,
    _TrendCase,
    assert_direction_counts,
    assert_month_fields,
    assert_rows_sum,
    assert_trend_limited,
    assert_trend_offset_exact,
    assert_trend_rows_refuse_foreign,
    assert_trend_single,
    assert_trend_unknown,
    assert_trend_validation,
    asset_cases,
    asset_revenue_trend,
    asset_revenue_trend_report,
    asset_revenue_trend_rows,
    audit_count,
    category_revenue_trend,
    category_revenue_trend_report,
    category_revenue_trend_rows,
    customer_revenue_trend,
    datetime,
    depot_revenue_trend,
    depot_revenue_trend_report,
    depot_revenue_trend_rows,
    entry_codes,
    hire_span,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_reservation,
    insert_returned_rental,
    kit_cases,
    kit_revenue_trend,
    offset_trend_report,
    partial_trend_report,
    pytest,
    raises_code,
    read_only,
    run_asset_case,
    run_customer_case,
    run_kit_case,
    run_scoped_case,
    scoped_cases,
    seed_asset_trend_registry,
    seed_customer_money_world,
    seed_fleet,
    set_asset_status,
    timedelta,
    timezone,
    trend_scopes,
)

# --- asset scope ---


def _seed_revenue(store: Store) -> None:
    customer, gen1, gen2, saw, old, _idle = seed_asset_trend_registry(store, replacement=True)

    hire_span(store, 1, customer, [gen1], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z", 50_000)
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

    hire_span(store, 2, customer, [saw], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes the odd cent (NORTH, earlier asset code).
    hire_span(store, 3, customer, [old, gen2], "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    hire_span(store, 4, customer, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")
    return store


ASSET_METRICS: tuple[Metric, ...] = (
    Metric(
        "revenue",
        _seed_revenue,
        asset_revenue_trend_report,
        asset_revenue_trend,
        asset_revenue_trend_rows,
        TREND_START,
        TREND_MAY_END,
        (
            Case(
                "exact_months_trend_and_ranking",
                True,
                (
                    Report("report", read_only=True),
                    At("report.months"),
                    M(month=["2026-01", "2026-02", "2026-03", "2026-04"]),
                    AllTrue("report.months", "complete"),
                    Order(
                        "report.assets",
                        "asset_code",
                        ["GEN-1", "SAW-1", "GEN-2", "OLD-1", "IDLE-1"],
                    ),
                    At("report.assets.GEN-1"),
                    F(rank=1),
                    At("report.assets.GEN-1.months"),
                    M(net_revenue_cents=[10000, 20000, 30000, 40000]),
                    M(gross_revenue_cents=[10000, 25000, 30000, 40000]),
                    M(credits_cents=[0, 5000, 0, 0]),
                    M(cumulative_net_cents=[10000, 30000, 60000, 100000]),
                    M(change_cents=[None, 10000, 10000, 10000]),
                    M(change_percent=[None, 100.0, 50.0, 33.33]),
                    M(trailing_3m_average_net_cents=[None, None, 20000.0, 30000.0]),
                    At("report.assets.GEN-1.months.1"),
                    F(credit_rate_percent=20.0),
                    At("report.assets.GEN-1.months.0"),
                    F(share_of_scope_net_percent=16.67),
                    At("report.assets.GEN-1"),
                    F(gross_revenue_cents=105000, credits_cents=5000, net_revenue_cents=100000),
                    F(rental_cents=100000, damage_cents=0, charge_count=6, rental_count=1),
                    F(direction="growing", slope_cents_per_month=10000.0),
                    F(intercept_cents=10000.0, mean_monthly_net_cents=25000.0),
                    F(annualised_run_rate_cents=300000.0, first_half_net_cents=30000),
                    F(second_half_net_cents=70000, momentum_cents=40000, momentum_percent=133.33),
                    F(peak_month="2026-04", peak_net_cents=40000, trough_month="2026-01"),
                    F(growth_streak_months=3, decline_streak_months=0),
                    F(share_of_scope_net_percent=47.62, credit_rate_percent=4.76),
                    F(rental_share_percent=100.0, net_per_rental_cents=100000.0),
                    F(net_per_charge_cents=16666.67, reasons=[]),
                    At("report.assets.SAW-1"),
                    F(rank=2, net_revenue_cents=100000, direction="declining"),
                    F(slope_cents_per_month=(-10000.0), momentum_cents=(-40000)),
                    F(momentum_percent=(-57.14), decline_streak_months=3),
                    F(reasons=["declining_revenue"]),
                    At("report.assets.GEN-2"),
                    F(net_revenue_cents=5001, direction="insufficient_data"),
                    F(reasons=["single_active_month"]),
                    At("report.assets.OLD-1"),
                    F(net_revenue_cents=5000),
                    F(reasons=["single_active_month", "revenue_after_retirement"]),
                    At("report.assets.IDLE-1"),
                    F(net_revenue_cents=0, direction="insufficient_data"),
                    Is("report.assets.IDLE-1.peak_month", None),
                    Is("report.assets.IDLE-1.net_per_rental_cents", None),
                    F(reasons=["no_revenue"]),
                ),
            ),
            Case(
                "fleet_months_and_reconciliation",
                True,
                (
                    Report("report"),
                    At("report.fleet_months"),
                    M(net_revenue_cents=[60001, 50000, 50000, 50000]),
                    M(unattributed_net_revenue_cents=[0, 7777, (-777), 0]),
                    M(rental_count=[3, 2, 2, 2], active_asset_count=[4, 2, 2, 2]),
                    At("report.fleet_months.-1"),
                    F(cumulative_net_cents=210001),
                    At("report.totals"),
                    F(asset_count=5, active_asset_count=4, month_count=4),
                    F(gross_revenue_cents=215001, credits_cents=5000, net_revenue_cents=210001),
                    F(unattributed_gross_revenue_cents=7777, unattributed_credits_cents=777),
                    F(unattributed_net_revenue_cents=7000, out_of_scope_net_revenue_cents=0),
                    F(window_gross_revenue_cents=222778, window_credits_cents=5777),
                    F(window_net_revenue_cents=217001, window_charge_count=13),
                    F(window_rental_count=4),
                    SumPathsEq(
                        (
                            (1, "report.totals.gross_revenue_cents"),
                            (1, "report.totals.unattributed_gross_revenue_cents"),
                            (1, "report.totals.out_of_scope_gross_revenue_cents"),
                        ),
                        _path("report.totals.window_gross_revenue_cents"),
                    ),
                    SumPathsEq(
                        (
                            (1, "report.totals.credits_cents"),
                            (1, "report.totals.unattributed_credits_cents"),
                            (1, "report.totals.out_of_scope_credits_cents"),
                        ),
                        _path("report.totals.window_credits_cents"),
                    ),
                    SumPathsEq(
                        (
                            (1, "report.totals.net_revenue_cents"),
                            (1, "report.totals.unattributed_net_revenue_cents"),
                            (1, "report.totals.out_of_scope_net_revenue_cents"),
                        ),
                        _path("report.totals.window_net_revenue_cents"),
                    ),
                    DirectionCounts(growing=1, stable=0, declining=1, insufficient_data=3),
                ),
            ),
            Case(
                "filters_limit_single_and_rows",
                True,
                (
                    Report("north", depot_code="NORTH"),
                    Order("north.assets", "asset_code", ["GEN-1", "GEN-2", "OLD-1"]),
                    At("north.totals"),
                    F(net_revenue_cents=110001, gross_revenue_cents=115001),
                    F(out_of_scope_net_revenue_cents=100000),
                    F(out_of_scope_gross_revenue_cents=100000),
                    SumPathsEq(
                        (
                            (1, "north.totals.net_revenue_cents"),
                            (1, "north.totals.unattributed_net_revenue_cents"),
                            (1, "north.totals.out_of_scope_net_revenue_cents"),
                        ),
                        _path("north.totals.window_net_revenue_cents"),
                    ),
                    F(window_net_revenue_cents=217001),
                    Report("tool", category_code="TOOL"),
                    Order("tool.assets", "asset_code", ["SAW-1", "IDLE-1"]),
                    At("tool.totals"),
                    F(net_revenue_cents=100000),
                    Report("both", depot_code="SOUTH", category_code="POWER"),
                    At("both"),
                    F(assets=[]),
                    At("both.totals"),
                    F(net_revenue_cents=0, out_of_scope_net_revenue_cents=210001),
                    Helper(
                        assert_trend_limited,
                        ("assets", "asset_code", ["GEN-1", "SAW-1"]),
                        limit=2,
                        count_field="asset_count",
                        count=2,
                        totals={"net_revenue_cents": 210001},
                    ),
                    SingleCheck("SAW-1", 2, totals={"net_revenue_cents": 210001}),
                    Raises(
                        NotFoundError,
                        "asset_not_found",
                        SINGLE,
                        (WORLD, "NOPE-1", ASSET_START, ASSET_END),
                    ),
                    Bind("rows", ROWS, (_call(REPORT, WORLD, ASSET_START, ASSET_END),)),
                    Len("rows", 20),
                    At("rows.0"),
                    F(asset_code="GEN-1", month="2026-01", net_revenue_cents=10000),
                    SumEq("rows", "net_revenue_cents", 210001),
                    ForeignRows(),
                ),
            ),
            Case(
                "partial_months_offset_and_empty",
                True,
                (
                    Bind("partial", partial_trend_report, (REPORT, WORLD)),
                    At("partial.months"),
                    M(month=["2026-01", "2026-02"]),
                    At("partial.totals"),
                    F(window_net_revenue_cents=(50000 + 7777)),
                    Bind("offset", offset_trend_report, (REPORT, WORLD)),
                    At("offset.totals"),
                    F(window_net_revenue_cents=217001),
                    EmptyReport("empty"),
                    At("empty"),
                    F(assets=[]),
                    At("empty.totals"),
                    F(net_revenue_cents=0, window_net_revenue_cents=0),
                    At("empty.fleet_months"),
                    M(net_revenue_cents=[0, 0, 0, 0]),
                ),
            ),
            Case(
                "validation",
                True,
                (
                    Call(
                        assert_trend_validation,
                        (REPORT, WORLD, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"),
                        filters={"depot_code": "EAST", "category_code": "HEAVY"},
                    ),
                ),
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

# --- customer_revenue: Customer revenue trend: exact rolling, yield and concentration. ---

_REVENUE_CREATED = "2025-12-01T00:00:00Z"


def _revenue_by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def _revenue_seed(store, _window):
    return seed_customer_money_world(
        store,
        alpha=(10000, 20000, 30000, 40000, 50000, 60000),
        beta=(60000, 50000, 40000, 30000, 20000, 10000),
        gamma=(20000, 20000, 20000, 20000, 20000, 20000),
        delta=(0, 0, 50000, 0, 0, 0),
        excluded_end="2026-07-01T00:00:00Z",
        gamma_blocked=True,
    )


def _revenue_rolling_run_rate_and_quarter_change_exact(world, _tmp_path, window, _params):
    START, END = window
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
    rows = _revenue_by_code(report)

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


def _revenue_yield_fleet_concentration_and_totals_exact(world, _tmp_path, window, _params):
    START, END = window
    report = customer_revenue_trend.revenue_trend_report(world, START, END)
    rows = _revenue_by_code(report)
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


def _revenue_partial_months_filter_limit_single_and_rows(world, _tmp_path, window, _params):
    START, END = window
    partial = customer_revenue_trend.revenue_trend_report(
        world,
        datetime(2026, 2, 15, tzinfo=timezone.utc),
        datetime(2026, 4, 15, tzinfo=timezone.utc),
    )
    assert [segment["complete"] for segment in partial["months"]] == [False, True, False]
    assert partial["totals"]["net_cents"] == 230000
    alpha = _revenue_by_code(partial)["ALPHA"]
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


def _revenue_offset_text_and_read_only(world, _tmp_path, _window, _params):
    before = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None
    report = customer_revenue_trend.revenue_trend_report(
        world, "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00"
    )
    assert report["totals"]["net_cents"] == 590000
    after = world.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert after is not None
    assert after["n"] == before["n"]


def _revenue_empty_store_and_single_month(store, _tmp_path, window, _params):
    START, END = window
    empty = customer_revenue_trend.revenue_trend_report(store, START, END)
    assert empty["customers"] == []
    assert empty["totals"]["net_cents"] == 0
    assert empty["totals"]["top_customer"] is None
    assert empty["totals"]["top_gross_customer"] is None
    assert empty["totals"]["gross_hhi"] is None
    assert empty["fleet_months"][5]["rolling_3m_net_cents"] == 0
    assert empty["fleet_months"][5]["active_customer_share_percent"] is None

    customer = insert_customer(store, "SOLO")
    _revenue_rental(store, customer, [("rental", 12000, "2026-01-05T09:00:00Z")])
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


def _revenue_validation(world, _tmp_path, window, _params):
    START, END = window
    report = customer_revenue_trend.revenue_trend_report
    assert_trend_validation(report, world, "2026-01-01T00:00:00Z", "2026-07-01T00:00:00Z")
    with raises_code(ValidationError, "bad_code"):
        report(world, START, END, customer_code="not a code")


CUSTOMER_CASES: list[_TrendCase] = [
    *_metric_cases(
        "customer_revenue",
        _revenue_seed,
        (TREND_START, TREND_JUL_END),
        [
            (
                "rolling_run_rate_and_quarter_change_exact",
                _revenue_rolling_run_rate_and_quarter_change_exact,
            ),
            (
                "yield_fleet_concentration_and_totals_exact",
                _revenue_yield_fleet_concentration_and_totals_exact,
            ),
            (
                "partial_months_filter_limit_single_and_rows",
                _revenue_partial_months_filter_limit_single_and_rows,
            ),
            ("offset_text_and_read_only", _revenue_offset_text_and_read_only),
            ("empty_store_and_single_month", _revenue_empty_store_and_single_month, None),
            ("validation", _revenue_validation),
        ],
    ),
]


@pytest.mark.parametrize("case", CUSTOMER_CASES, ids=_case_id)
def test_customer_trend_table(case: _TrendCase, store: Store, tmp_path: Path) -> None:
    run_customer_case(case, store, tmp_path)


# --- kit scope ---

# --- revenue: Kit revenue trend: monthly attributed cents, whole/partial, slopes. ---


def seed_revenue(store: Store) -> None:
    """KIT-A whole, drill alone, KIT-B whole, KIT-A whole again.

    Jan KIT-A whole 20,001 (GEN-1 10,001 with the remainder cent,
    DRILL-1 10,000); Feb drill alone 8,000 and SAW-1 7,000 (no kit);
    Mar KIT-B whole 30,000 and a line-less 999; Apr KIT-A whole
    40,000 + 2,000 damage - 1,000 credit. Charges before the window
    and at its end are outside.
    """
    seed_fleet(store, kits=True)
    _kit_hire(
        store,
        1,
        [1, 3],
        [
            ("rental", 555, datetime(2025, 12, 31, tzinfo=UTC)),
            ("rental", 20001, _month(1)),
            ("late", 777, MAY_END),
        ],
    )
    _kit_hire(store, 2, [3], [("rental", 8000, _month(2))])
    _kit_hire(store, 3, [2, 3], [("rental", 30000, _month(3))])
    _kit_hire(
        store,
        4,
        [1, 3],
        [("rental", 40000, _month(4)), ("damage", 2000, _month(4)), ("rental", -1000, _month(4))],
    )
    _kit_hire(store, 5, [4], [("rental", 7000, _month(2))])
    _kit_hire(store, 6, [], [("other", 999, _month(3))])


def _kit_revenue_exact_monthly_trend(store: Store, tmp_path: Path) -> None:
    seed_revenue(store)
    with read_only(store):
        report = kit_revenue_trend.kit_revenue_trend_report(store, MAY_START, MAY_END)
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in kit_a["months"])
    assert [m["net_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 41000]
    assert [m["gross_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 42000]
    assert [m["credits_cents"] for m in kit_a["months"]] == [0, 0, 0, 1000]
    assert [m["whole_kit_net_cents"] for m in kit_a["months"]] == [20001, 0, 0, 41000]
    assert [m["partial_net_cents"] for m in kit_a["months"]] == [0, 8000, 15000, 0]
    assert [m["cumulative_net_cents"] for m in kit_a["months"]] == [20001, 28001, 43001, 84001]
    assert [m["change_cents"] for m in kit_a["months"]] == [None, -12001, 7000, 26000]
    assert [m["change_percent"] for m in kit_a["months"]] == [None, -60.0, 87.5, 173.33]
    assert [m["charge_count"] for m in kit_a["months"]] == [1, 1, 1, 3]
    assert [m["whole_kit_rentals"] for m in kit_a["months"]] == [1, 0, 0, 1]
    assert kit_a["months"][3]["rental_cents"] == 39000
    assert kit_a["months"][3]["damage_cents"] == 2000
    assert kit_a["gross_revenue_cents"] == 85001
    assert kit_a["credits_cents"] == 1000
    assert kit_a["net_revenue_cents"] == 84001
    assert kit_a["whole_kit_net_cents"] == 61001
    assert kit_a["partial_net_cents"] == 23000
    assert kit_a["whole_kit_share_percent"] == 72.62
    assert kit_a["rental_cents"] == 82001
    assert kit_a["damage_cents"] == 2000
    assert kit_a["late_cents"] == 0  # at the window end: outside
    assert kit_a["rental_count"] == 4
    assert kit_a["whole_kit_rentals"] == 2
    assert kit_a["partial_rentals"] == 2
    assert kit_a["active_month_count"] == 4
    assert kit_a["first_active_month"] == "2026-01"
    assert kit_a["last_active_month"] == "2026-04"
    assert kit_a["mean_monthly_net_cents"] == 21000.25
    assert kit_a["slope_cents_per_month"] == 6999.7
    assert kit_a["intercept_cents"] == 10500.7
    assert kit_a["direction"] == "improving"
    assert kit_a["first_half_net_cents"] == 28001
    assert kit_a["second_half_net_cents"] == 56000
    assert kit_a["momentum_cents"] == 27999
    assert kit_a["momentum_percent"] == 99.99
    assert kit_a["volatility_cents"] == 12308.51
    assert kit_a["peak_month"] == "2026-04"
    assert kit_a["peak_net_cents"] == 41000
    assert kit_a["trough_month"] == "2026-02"
    assert kit_a["trough_net_cents"] == 8000
    assert kit_a["growth_streak_months"] == 2
    assert kit_a["decline_streak_months"] == 1
    assert kit_a["flags"] == []

    # The drill counts again in KIT-B; only March is whole.
    assert kit_b["rank"] == 2
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 8000, 30000, 20500]
    assert kit_b["gross_revenue_cents"] == 69000
    assert kit_b["credits_cents"] == 500
    assert kit_b["net_revenue_cents"] == 68500
    assert kit_b["whole_kit_net_cents"] == 30000
    assert kit_b["partial_net_cents"] == 38500
    assert kit_b["whole_kit_share_percent"] == 43.8
    assert kit_b["slope_cents_per_month"] == 5350.0
    assert kit_b["intercept_cents"] == 9100.0
    assert kit_b["direction"] == "improving"
    assert kit_b["momentum_cents"] == 32500
    assert kit_b["volatility_cents"] == 8820.25
    assert kit_b["peak_month"] == "2026-03"
    assert kit_b["flags"] == ["mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["net_revenue_cents"] == 0
    assert empty["whole_kit_share_percent"] is None
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["flags"] == ["empty"]
    assert all(m["net_cents"] == 0 for m in empty["months"])

    fleet = report["fleet_months"]
    assert [m["net_cents"] for m in fleet] == [20001, 15000, 30999, 41000]
    assert [m["gross_cents"] for m in fleet] == [20001, 15000, 30999, 42000]
    assert [m["unattributed_net_cents"] for m in fleet] == [0, 0, 999, 0]
    assert [m["kit_attributed_net_cents"] for m in fleet] == [30001, 16000, 45000, 61500]
    assert [m["whole_kit_net_cents"] for m in fleet] == [20001, 0, 30000, 41000]
    assert [m["active_kits"] for m in fleet] == [2, 2, 2, 2]
    assert [m["cumulative_net_cents"] for m in fleet] == [20001, 35001, 66000, 107000]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["improving_count"] == 2
    assert totals["insufficient_data_count"] == 1
    assert totals["window_gross_cents"] == 108000
    assert totals["window_credits_cents"] == 1000
    assert totals["window_net_cents"] == 107000
    assert totals["unattributed_net_cents"] == 999
    # Overlap: the drill's shares count in both kits, so attributed
    # exceeds the window net even though SAW-1 reaches no kit.
    assert totals["kit_attributed_net_cents"] == 152501
    assert totals["kit_gross_cents"] == 154001
    assert totals["kit_credits_cents"] == 1500
    assert totals["whole_kit_net_cents"] == 91001
    assert totals["partial_net_cents"] == 61500
    assert totals["whole_kit_share_percent"] == 59.67
    assert totals["fleet_slope_cents_per_month"] == 7899.6
    assert totals["fleet_direction"] == "improving"
    assert totals["fleet_mean_monthly_net_cents"] == 26750.0
    assert totals["fleet_momentum_cents"] == 36998
    assert totals["fleet_peak_month"] == "2026-04"
    assert totals["fleet_trough_month"] == "2026-02"


def _kit_revenue_partial_months_declining_and_silent(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    # KIT-A whole in January only, then silence; window clips both
    # January and March, February is complete and silent.
    _kit_hire(store, 1, [1, 3], [("rental", 20000, _month(1, 20))])
    report = kit_revenue_trend.kit_revenue_trend_report(
        store, datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 3, 15, tzinfo=UTC)
    )
    kit_a = report["kits"][0]
    assert kit_a["kit_code"] == "KIT-A"
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert [m["complete"] for m in kit_a["months"]] == [False, True, False]
    assert kit_a["months"][0]["month_start"] == "2026-01-15T00:00:00Z"
    assert kit_a["months"][2]["month_end"] == "2026-03-15T00:00:00Z"
    assert [m["net_cents"] for m in kit_a["months"]] == [20000, 0, 0]
    assert kit_a["active_month_count"] == 1
    assert kit_a["direction"] == "insufficient_data"
    assert kit_a["slope_cents_per_month"] == -10000.0
    assert "silent_latest_month" in kit_a["flags"]
    kit_b = report["kits"][1]
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 0, 0]
    assert kit_b["flags"] == ["never_hired_whole", "mostly_partial", "silent_latest_month"]


def _kit_revenue_filter_limit_single_rows_and_retired(store: Store, tmp_path: Path) -> None:
    seed_revenue(store)
    only_b = kit_revenue_trend.kit_revenue_trend_report(store, MAY_START, MAY_END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["kit_attributed_net_cents"] == 68500
    assert only_b["totals"]["window_net_cents"] == 107000

    limited = kit_revenue_trend.kit_revenue_trend_report(store, MAY_START, MAY_END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["kit_attributed_net_cents"] == 152501
    assert len(limited["fleet_months"]) == 4

    single = kit_revenue_trend.kit_revenue_trend(store, "KIT-B", MAY_START, MAY_END)
    assert single["rank"] == 2
    assert single["net_revenue_cents"] == 68500
    assert single["starts_at"] == "2026-01-01T00:00:00Z"

    report = kit_revenue_trend.kit_revenue_trend_report(store, MAY_START, MAY_END)
    rows = kit_revenue_trend.kit_revenue_trend_rows(report)
    assert len(rows) == 12
    assert rows[0]["kit_code"] == "KIT-A"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["net_cents"] == 20001
    assert rows[0]["cumulative_net_cents"] == 20001
    assert rows[0]["change_cents"] is None
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    assert_rows_sum(rows, "net_cents", 152501)
    assert_trend_rows_refuse_foreign(
        kit_revenue_trend.kit_revenue_trend_rows, "kits", "kit_code", "KIT-A"
    )

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_revenue_trend.kit_revenue_trend(store, "KIT-B", MAY_START, MAY_END)
    assert kit_b["has_unrentable_component"] is True
    assert "has_unrentable_component" in kit_b["flags"]
    assert kit_b["net_revenue_cents"] == 68500


def _kit_revenue_empty_store_and_offset_equivalence(store: Store, tmp_path: Path) -> None:
    report = kit_revenue_trend.kit_revenue_trend_report(store, MAY_START, MAY_END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["window_net_cents"] == 0
    assert report["totals"]["whole_kit_share_percent"] is None
    assert report["totals"]["fleet_direction"] == "insufficient_data"
    assert all(m["net_cents"] == 0 for m in report["fleet_months"])

    seed_revenue(store)
    assert_trend_offset_exact(
        kit_revenue_trend.kit_revenue_trend_report,
        store,
        MAY_START,
        MAY_END,
        "2026-01-01T02:00:00+02:00",
        "2026-05-01T02:00:00+02:00",
        "2026-01-01T00:00:00Z",
    )


def _kit_revenue_validation_matrix(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    assert_trend_validation(
        kit_revenue_trend.kit_revenue_trend_report,
        store,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
    )
    assert_trend_unknown(
        store,
        MAY_START,
        MAY_END,
        "KIT-Z",
        single=kit_revenue_trend.kit_revenue_trend,
        entity="kit",
        report=kit_revenue_trend.kit_revenue_trend_report,
        filters=("kit",),
    )
    with raises_code(ValidationError, "bad_code"):
        kit_revenue_trend.kit_revenue_trend(store, "not a kit!", MAY_START, MAY_END)


KIT_METRIC = (
    "revenue",
    seed_revenue,
    (
        (False, _kit_revenue_exact_monthly_trend),
        (False, _kit_revenue_partial_months_declining_and_silent),
        (False, _kit_revenue_filter_limit_single_rows_and_retired),
        (False, _kit_revenue_empty_store_and_offset_equivalence),
        (False, _kit_revenue_validation_matrix),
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

# --- revenue -------------------------------------------------------------
# Category and depot revenue trend: exact monthly figures and reconciliation.
#
# One parametrized suite per scope; the seeded world and every expected
# number are the ones the two single-scope suites asserted.

REVENUE_START = "2026-01-01T00:00:00Z"

REVENUE_END = "2026-05-01T00:00:00Z"

REVENUE_SCOPES = trend_scopes(
    (category_revenue_trend_report, category_revenue_trend, category_revenue_trend_rows),
    (depot_revenue_trend_report, depot_revenue_trend, depot_revenue_trend_rows),
)


def _revenue_hire(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    at: str,
    charges: list[tuple[str, int, str]],
) -> None:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10000) for asset_id in asset_ids],
        starts_at=at,
        ends_at="2027-01-01T09:00:00Z",
        status="fulfilled",
        quoted_cents=10000,
    )
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation_id, at, at, at, at),
    )
    rental_id = int(cursor.lastrowid or 0)
    for kind, cents, charged_at in charges:
        insert_charge(store, rental_id, kind, cents, charged_at)
    store.connection.commit()


def _scoped_revenue_by_code(
    report: dict[str, Any], scope: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    return {row[scope["code"]]: row for row in report[scope["entries"]]}


def _revenue_seed_world(store: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        """Jan-Apr 2026: POWER and TOOLS split one hire, then diverge.

        Rental 1 (GEN-1 POWER at NORTH + DRILL-1 TOOLS at SOUTH) bills
        30,001 in January and a -1,001 damage credit in February, so the
        remainder cent lands on GEN-1 by depot-then-asset order. Rental 2
        (DRILL-1) bills TOOLS 20,000 in February and 10,000 in March;
        rental 3 (GEN-1) bills POWER 5,000 in March; rental 4 has no lines
        and bills 777 unattributed in February. Charges in December and
        May sit outside the window. EMPTY holds no assets.
        """
        north, south = insert_depots(store, "NORTH", "SOUTH")
        power = insert_category(store, "POWER")
        tools = insert_category(store, "TOOLS")
        insert_category(store, "EMPTY")
        customer = insert_customer(store, "CUST-1")
        gen = insert_asset(store, "GEN-1", north, power)
        drill = insert_asset(store, "DRILL-1", south, tools)
        insert_asset(store, "SAW-1", south, tools)
        insert_returned_rental(
            store,
            1,
            customer,
            [gen, drill],
            checked_out_at="2026-01-05T09:00:00Z",
            due_at="2026-01-07T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_returned_rental(
            store,
            2,
            customer,
            [drill],
            checked_out_at="2026-02-03T09:00:00Z",
            due_at="2026-02-05T09:00:00Z",
            deposit_held_cents=20000,
        )
        insert_returned_rental(
            store,
            3,
            customer,
            [gen],
            checked_out_at="2026-03-03T09:00:00Z",
            due_at="2026-03-04T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-02-10T09:00:00Z",
            due_at="2026-02-11T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
        insert_charge(store, 1, "damage", -1001, "2026-02-06T09:00:00Z")
        insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
        insert_charge(store, 2, "rental", 10000, "2026-03-03T09:00:00Z")
        insert_charge(store, 3, "rental", 5000, "2026-03-03T10:00:00Z")
        insert_charge(store, 4, "other", 777, "2026-02-10T09:00:00Z")
        insert_charge(store, 1, "rental", 99999, "2025-12-31T09:00:00Z")
        insert_charge(store, 1, "rental", 88888, "2026-05-01T00:00:00Z")


def _seed_revenue_world(store: Store, scope: dict[str, Any], check_name: str) -> Store:
    del check_name  # seed is check-independent
    if scope["name"] == "depot":
        north, south = insert_depots(store, "NORTH", "SOUTH")
        east = insert_depot(store, "EAST", active=0)
        power = insert_category(store, "POWER")
        gen = insert_asset(store, "GEN-1", north, power)
        drill = insert_asset(store, "DRILL-1", south, power)
        insert_asset(store, "SAW-1", east, power)
        customer = insert_customer(store, "ACME")
        for month, north_cents, south_cents in (
            ("01", 10000, 40000),
            ("02", 20000, 30000),
            ("03", 30000, 20000),
            ("04", 40000, 10000),
        ):
            at = f"2026-{month}-10T09:00:00Z"
            _revenue_hire(store, customer, [gen], at, [("rental", north_cents, at)])
            _revenue_hire(store, customer, [drill], at, [("rental", south_cents, at)])
        _revenue_hire(
            store, customer, [], "2026-02-10T09:00:00Z", [("other", 777, "2026-02-10T09:00:00Z")]
        )
        _revenue_hire(
            store, customer, [], "2026-03-10T09:00:00Z", [("other", -777, "2026-03-10T09:00:00Z")]
        )
        return store
    return store


def _check_revenue_exact_trend_and_reconciliation(
    store: Store, scope: dict[str, Any], world: Store
) -> None:
    if scope["name"] == "category":
        _revenue_seed_world(store, scope)
        before = audit_count(store)
        report = scope["report"](store, REVENUE_START, REVENUE_END)
        assert audit_count(store) == before  # read-only
        assert entry_codes(report, scope["entries"], scope["code"]) == [
            "TOOLS",
            "POWER",
            "unattributed",
            "EMPTY",
        ]
        entries = _scoped_revenue_by_code(report, scope)

        tools = entries["TOOLS"]
        assert tools["rank"] == 1 and tools["asset_count"] == 2
        assert [m["net_cents"] for m in tools["months"]] == [15000, 19500, 10000, 0]
        assert tools["gross_revenue_cents"] == 45000
        assert tools["credits_cents"] == 500
        assert tools["net_cents"] == 44500
        assert tools["core_cents"] == 45000 and tools["friction_cents"] == -500
        assert tools["rental_cents"] == 45000 and tools["damage_cents"] == -500
        assert tools["charge_count"] == 4 and tools["rental_count"] == 2
        assert tools["net_share_percent"] == 68.7
        assert tools["net_per_asset_cents"] == 22250.0
        assert tools["credit_rate_percent"] == 1.11
        assert tools["mean_monthly_net_cents"] == 11125.0
        assert tools["slope_cents_per_month"] == -5450.0
        assert tools["direction"] == "declining"
        assert tools["first_half_net_cents"] == 34500
        assert tools["second_half_net_cents"] == 10000
        assert tools["momentum_cents"] == -24500
        assert tools["momentum_percent"] == -71.01
        assert tools["first_half_share_percent"] == 69.31
        assert tools["second_half_share_percent"] == 66.67
        assert tools["share_change_points"] == -2.64
        assert tools["volatility_cents"] == 7248.92
        assert tools["coefficient_of_variation_percent"] == 65.16
        assert tools["peak_month"] == "2026-02" and tools["peak_net_cents"] == 19500
        assert tools["trough_month"] == "2026-04" and tools["trough_net_cents"] == 0
        assert tools["active_month_count"] == 3
        assert tools["reasons"] == ["declining", "volatile"]

        first = entries["POWER"]
        assert first["rank"] == 2 and first["asset_count"] == 1
        # Remainder cents: January 15,001 to POWER, February -501.
        assert [m["net_cents"] for m in first["months"]] == [15001, -501, 5000, 0]
        assert first["gross_revenue_cents"] == 20001
        assert first["credits_cents"] == 501
        assert first["net_cents"] == 19500
        assert first["net_share_percent"] == 30.1
        assert first["net_per_asset_cents"] == 19500.0
        assert first["credit_rate_percent"] == 2.5
        assert first["slope_cents_per_month"] == -3950.2
        assert first["direction"] == "declining"
        assert first["momentum_cents"] == -9500
        assert first["momentum_percent"] == -65.52
        assert first["first_half_share_percent"] == 29.13
        assert first["second_half_share_percent"] == 33.33
        assert first["share_change_points"] == 4.2
        assert first["volatility_cents"] == 6229.34
        assert first["coefficient_of_variation_percent"] == 127.78
        assert first["peak_month"] == "2026-01" and first["peak_net_cents"] == 15001
        assert first["trough_month"] == "2026-02" and first["trough_net_cents"] == -501
        assert first["reasons"] == ["declining", "volatile"]
        february = first["months"][1]
        assert february["gross_revenue_cents"] == 0
        assert february["credits_cents"] == 501
        assert february["cumulative_net_cents"] == 14500
        assert february["change_cents"] == -15502
        assert february["change_percent"] == -103.34
        assert february["share_of_fleet_net_percent"] == -2.53
        assert february["credit_rate_percent"] is None
        assert february["friction_share_percent"] is None
        assert february["charge_count"] == 1 and february["rental_count"] == 1

        unattributed = entries["unattributed"]
        assert unattributed["net_cents"] == 777
        assert unattributed["asset_count"] == 0
        assert unattributed["net_per_asset_cents"] is None
        assert unattributed["direction"] == "insufficient_data"
        assert unattributed["reasons"] == ["volatile"]

        empty = entries["EMPTY"]
        assert empty["net_cents"] == 0 and empty["charge_count"] == 0
        assert empty["direction"] == "insufficient_data"
        assert empty["peak_month"] is None and empty["trough_month"] is None
        assert empty["reasons"] == ["no_revenue", scope["empty_reason"]]

        fleet = report["fleet_months"]
        assert [m["net_cents"] for m in fleet] == [30001, 19776, 15000, 0]
        assert [m["cumulative_net_cents"] for m in fleet] == [30001, 49777, 64777, 64777]
        assert fleet[1]["change_cents"] == -10225
        assert fleet[1]["change_percent"] == -34.08
        assert [m[scope["active_count"]] for m in fleet] == [2, 2, 2, 0]
        assert all(m["complete"] for m in fleet)
        # Category months reconcile to fleet months cent-for-cent.
        for index, fleet_month in enumerate(fleet):
            assert (
                sum(e["months"][index]["net_cents"] for e in entries.values())
                == (fleet_month["net_cents"])
            )

        totals = report["totals"]
        assert totals[scope["count"]] == 3 and totals["entry_count"] == 4
        assert totals[scope["active_count"]] == 2 and totals["month_count"] == 4
        assert totals["gross_revenue_cents"] == 65778
        assert totals["credits_cents"] == 1001
        assert totals["net_cents"] == 64777
        assert totals["core_cents"] == 65001
        assert totals["friction_cents"] == -1001
        assert totals["other_cents"] == 777
        assert totals["rental_cents"] == 65001 and totals["damage_cents"] == -1001
        assert totals["charge_count"] == 6
        assert totals["unattributed_net_cents"] == 777
        assert_direction_counts(totals, improving=0, stable=0, declining=2, insufficient_data=2)
        assert totals[scope["top"]] == "TOOLS"
        assert report["truncated"] is False
    else:
        before = audit_count(world)
        report = scope["report"](world, REVENUE_START, REVENUE_END)
        assert audit_count(world) == before
        rows = {entry[scope["code"]]: entry for entry in report[scope["entries"]]}
        first, second = rows["NORTH"], rows["SOUTH"]
        assert [month["net_cents"] for month in first["months"]] == [10000, 20000, 30000, 40000]
        assert first["net_cents"] == second["net_cents"] == 100000
        assert first["rank"] == 1 and second["rank"] == 2
        assert first["direction"] == "improving" and second["direction"] == "declining"
        assert first["slope_cents_per_month"] == 10000.0
        assert first["intercept_cents"] == 10000.0
        assert second["slope_cents_per_month"] == -10000.0
        assert first["momentum_cents"] == 40000 and first["momentum_percent"] == 133.33
        assert second["momentum_cents"] == -40000 and second["momentum_percent"] == -57.14
        assert first["mean_monthly_net_cents"] == 25000.0
        assert first["volatility_cents"] == 11180.34
        assert first["coefficient_of_variation_percent"] == 44.72
        assert first["peak_month"] == "2026-04" and first["trough_month"] == "2026-01"
        assert first["growth_streak_months"] == 3 and second["decline_streak_months"] == 3
        assert first["net_share_percent"] == 50.0
        assert first["first_half_share_percent"] == 29.77
        assert first["second_half_share_percent"] == 70.55
        assert first["share_change_points"] == 40.78
        assert second["share_change_points"] == -39.23
        assert "share_falling" in second["reasons"] and "declining" in second["reasons"]
        assert_month_fields(first["months"], share_of_fleet_net_percent=[20.0, 39.39, 60.95, 80.0])
        assert first["months"][-1]["cumulative_net_cents"] == 100000
        assert first["core_cents"] == 100000 and first["rental_cents"] == 100000
        east = rows["EAST"]
        assert east["direction"] == "insufficient_data" and east["rank"] == 4
        assert east["reasons"] == ["no_revenue", "inactive_depot"]
        unattributed = rows["unattributed"]
        assert unattributed["net_cents"] == 0
        assert unattributed["gross_revenue_cents"] == unattributed["credits_cents"] == 777
        assert unattributed["direction"] == "declining"
        assert "credits_high" in unattributed["reasons"]
        fleet = report["fleet_months"]
        assert [month["net_cents"] for month in fleet] == [50000, 50777, 49223, 50000]
        assert [month["change_percent"] for month in fleet] == [None, 1.55, -3.06, 1.58]
        assert [month[scope["active_count"]] for month in fleet] == [2, 2, 2, 2]
        totals = report["totals"]
        assert totals["gross_revenue_cents"] == 200777
        assert totals["credits_cents"] == 777
        assert totals["net_cents"] == 200000
        assert totals["charge_count"] == 10
        assert totals["rental_cents"] == 200000 and totals["other_cents"] == 0
        assert totals["unattributed_net_cents"] == 0
        assert_direction_counts(totals, improving=1, stable=0, declining=2, insufficient_data=1)
        assert totals[scope["top"]] == "NORTH"
        assert sum(entry["net_cents"] for entry in report[scope["entries"]]) == totals["net_cents"]


def _check_revenue_limit_filter_single_and_rows(store: Store, scope: dict[str, Any]) -> None:
    _revenue_seed_world(store, scope)
    assert_trend_limited(
        scope["report"],
        store,
        REVENUE_START,
        REVENUE_END,
        scope["entries"],
        scope["code"],
        ["TOOLS", "POWER"],
        limit=2,
        totals={"net_cents": 64777},
    )

    filtered = scope["report"](store, REVENUE_START, REVENUE_END, category_code="POWER")
    assert [e[scope["code"]] for e in filtered[scope["entries"]]] == ["POWER"]
    assert filtered[scope["entries"]][0]["rank"] == 2  # fleet rank kept
    assert filtered["totals"]["net_cents"] == 64777

    assert_trend_single(
        scope["trend"],
        store,
        "unattributed",
        REVENUE_START,
        REVENUE_END,
        "category",
        scope["code"],
        3,
        totals={"top_category": "TOOLS"},
    )

    rows = scope["rows"](scope["report"](store, REVENUE_START, REVENUE_END))
    assert len(rows) == 16  # four entries, four months each
    power_feb = next(r for r in rows if r[scope["code"]] == "POWER" and r["month"] == "2026-02")
    assert power_feb["net_cents"] == -501 and power_feb["rank"] == 2
    assert power_feb["direction"] == "declining"

    with raises_code(NotFoundError, scope["not_found"]):
        scope["report"](store, REVENUE_START, REVENUE_END, category_code="NOPE")
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: [{scope["code"]: "POWER"}]})
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({})


def _check_revenue_cross_scoped_split_exact(store: Store, scope: dict[str, Any]) -> None:
    first, second = insert_depots(store, "NORTH", "SOUTH")
    power = insert_category(store, "POWER")
    gen = insert_asset(store, "GEN-1", first, power)
    drill = insert_asset(store, "DRILL-1", second, power)
    customer = insert_customer(store, "ACME")
    at = "2026-02-10T09:00:00Z"
    _revenue_hire(
        store,
        customer,
        [drill, gen],
        at,
        [("rental", 30001, at), ("damage", -1001, at), ("other", 1, at)],
    )
    report = scope["report"](store, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    rows = {entry[scope["code"]]: entry for entry in report[scope["entries"]]}
    # Remainder cents land on the first line by depot code: NORTH.
    assert rows["NORTH"]["gross_revenue_cents"] == 15002
    assert rows["NORTH"]["credits_cents"] == 501
    assert rows["NORTH"]["net_cents"] == 14501
    assert rows["NORTH"]["core_cents"] == 15001
    assert rows["NORTH"]["friction_cents"] == -501
    assert rows["SOUTH"]["gross_revenue_cents"] == 15000
    assert rows["SOUTH"]["credits_cents"] == 500
    assert rows["SOUTH"]["net_cents"] == 14500
    # The one-cent charge leaves SOUTH a zero share, still touched.
    assert rows["SOUTH"]["other_cents"] == 0
    assert rows["SOUTH"]["charge_count"] == 3
    assert rows["SOUTH"]["rental_count"] == 1
    assert rows["NORTH"]["direction"] == "insufficient_data"
    assert rows["NORTH"]["slope_cents_per_month"] is None
    assert report["totals"]["net_cents"] == 29001
    assert report["totals"]["charge_count"] == 3
    assert report["fleet_months"][0]["charge_count"] == 3


def _check_revenue_partial_months_offset_and_empty_store(
    store: Store, scope: dict[str, Any], world: Store
) -> None:
    if scope["name"] == "category":
        empty = scope["report"](store, REVENUE_START, REVENUE_END)
        assert empty[scope["entries"]] == [] and empty["totals"]["net_cents"] == 0
        assert empty["totals"][scope["top"]] is None
        assert [m["net_cents"] for m in empty["fleet_months"]] == [0, 0, 0, 0]

        _revenue_seed_world(store, scope)
        partial = scope["report"](store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
        assert [m["month"] for m in partial["months"]] == ["2026-01", "2026-02", "2026-03"]
        assert [m["complete"] for m in partial["months"]] == [False, True, False]
        # January's charge predates the window; February and early March stay.
        assert partial["totals"]["net_cents"] == 19776 + 15000

        offset = scope["report"](store, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00")
        assert offset["starts_at"] == REVENUE_START and offset["ends_at"] == REVENUE_END
        assert offset["totals"]["net_cents"] == 64777
    else:
        report = scope["report"](world, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
        assert [month["complete"] for month in report["months"]] == [False, False]
        assert report["totals"]["net_cents"] == 50777
        single = scope["trend"](world, "SOUTH", REVENUE_START, REVENUE_END)
        assert single["depot"]["rank"] == 2
        assert single["totals"]["net_cents"] == 200000
        filtered = scope["report"](world, REVENUE_START, REVENUE_END, depot_code="unattributed")
        assert [entry[scope["code"]] for entry in filtered[scope["entries"]]] == ["unattributed"]
        assert filtered["totals"]["net_cents"] == 200000
        limited = assert_trend_limited(
            scope["report"],
            world,
            REVENUE_START,
            REVENUE_END,
            scope["entries"],
            scope["code"],
            ["NORTH"],
            limit=1,
            totals={"net_cents": 200000},
        )
        rows = scope["rows"](limited)
        assert len(rows) == 4
        assert rows[0][scope["code"]] == "NORTH" and rows[0]["month"] == "2026-01"
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({})
        with pytest.raises(NotFoundError):
            scope["trend"](world, "NOPE", REVENUE_START, REVENUE_END)


def _check_revenue_validation_matrix(store: Store, scope: dict[str, Any], world: Store) -> None:
    if scope["name"] == "category":
        _revenue_seed_world(store, scope)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, REVENUE_END, REVENUE_START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, REVENUE_START, REVENUE_START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](store, "2026-01-01T00:00:00Z", "2037-01-01T00:00:00Z")
        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, "2026-01-01T00:00:00.500Z", REVENUE_END)
        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, datetime(2026, 1, 1), REVENUE_END)

        with raises_code(ValidationError, "bad_time"):
            scope["report"](store, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), REVENUE_END)
        for bad_limit in (0, -1, 1001, True):
            with raises_code(ValidationError, "bad_int"):
                scope["report"](store, REVENUE_START, REVENUE_END, limit=bad_limit)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](store, REVENUE_START, REVENUE_END, limit=10**5000)
        with pytest.raises(ValidationError):
            scope["report"](store, REVENUE_START, REVENUE_END, category_code="")
    else:
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, REVENUE_END, REVENUE_START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, REVENUE_START, "2037-01-01T00:00:00Z")
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, REVENUE_START, REVENUE_END, limit=10**5000)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, REVENUE_START, REVENUE_END, limit=True)
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, "2026-01-01T00:00:00.500Z", REVENUE_END)

        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, datetime(2026, 1, 1, tzinfo=OffsetlessTz()), REVENUE_END)
        offset = scope["report"](
            world, datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=2))), REVENUE_END
        )
        assert offset["starts_at"] == "2025-12-31T22:00:00Z"


def _check_revenue_empty(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, REVENUE_START, REVENUE_END)
    assert report[scope["entries"]] == []
    assert report["totals"]["net_cents"] == 0
    assert report["totals"][scope["top"]] is None
    assert len(report["fleet_months"]) == 4
    with pytest.raises(NotFoundError):
        scope["report"](store, REVENUE_START, REVENUE_END, depot_code="unattributed")


SCOPED_METRIC = _Metric(
    "revenue",
    REVENUE_SCOPES,
    None,
    _seed_revenue_world,
    (
        _Check("exact_trend_and_reconciliation", _check_revenue_exact_trend_and_reconciliation),
        _Check(
            "limit_filter_single_and_rows",
            _check_revenue_limit_filter_single_and_rows,
            cases=(("category",),),
        ),
        _Check(
            "cross_scoped_split_exact",
            _check_revenue_cross_scoped_split_exact,
            cases=(("depot",),),
        ),
        _Check(
            "partial_months_offset_and_empty_store",
            _check_revenue_partial_months_offset_and_empty_store,
        ),
        _Check("validation_matrix", _check_revenue_validation_matrix),
        _Check("empty", _check_revenue_empty, cases=(("depot",),)),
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
