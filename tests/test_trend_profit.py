"""profit trend tests: every scope in one file.

Moved verbatim from the four scope tables (asset, customer, kit,
scoped); same checks, same hand-calculated expected numbers.  Shared
machinery lives in trend_table_support.
"""

from __future__ import annotations

from trend_table_support import (
    ASSET_END,
    ASSET_START,
    CREATED,
    MAY_END,
    MAY_START,
    REPORT,
    ROWS,
    SINGLE,
    TREND_MAY_END,
    TREND_START,
    UTC,
    WORLD,
    Any,
    At,
    Bind,
    BindHelper,
    Call,
    Callable,
    CallEq,
    Case,
    DirectionCounts,
    F,
    ForeignRows,
    Helper,
    Is,
    Len,
    M,
    Metric,
    NotFoundError,
    OffsetlessTz,
    Path,
    Raises,
    Report,
    RowsFields,
    RowsSum,
    SingleCheck,
    Store,
    SumPathsEq,
    ValidationError,
    _case_id,
    _Check,
    _kit_hire,
    _Metric,
    _metric_cases,
    _month,
    _path,
    _TrendCase,
    assert_direction_counts,
    assert_empty_trend,
    assert_month_fields,
    assert_profit_partial_offset,
    assert_rows_sum,
    assert_trend_limited,
    assert_trend_offset_exact,
    assert_trend_rows_refuse_foreign,
    assert_trend_single,
    assert_trend_unknown,
    assert_trend_validation,
    assert_unknown_trend_filters,
    asset_cases,
    asset_profit_trend,
    asset_profit_trend_report,
    asset_profit_trend_rows,
    audit_count,
    category_profit_trend,
    category_profit_trend_report,
    category_profit_trend_rows,
    customer_profit_trend,
    datetime,
    depot_profit_trend,
    depot_profit_trend_report,
    depot_profit_trend_rows,
    hire_span,
    insert_asset,
    insert_categories,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_maintenance_order,
    insert_payment,
    insert_returned_rental,
    kit_cases,
    kit_profit_trend,
    maintenance_span,
    pytest,
    raises_code,
    read_only,
    run_asset_case,
    run_customer_case,
    run_kit_case,
    run_scoped_case,
    scoped_cases,
    seed_discount_registry,
    seed_fleet,
    set_asset_status,
    stamp,
    timedelta,
    timezone,
    trend_scopes,
)

# --- asset scope ---


def _seed_profit(store: Store) -> None:
    # life_years=1 below: GEN-1/NEW-1 wear 1000/day, SAW-1 500/day,
    # IDLE-1 100/day; retired OLD-1 and zero-value GEN-2 wear nothing.
    north, south, power, tool = seed_discount_registry(store)
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=365000)
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=0)
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=182500)
    old = insert_asset(store, "OLD-1", north, power, replacement_cents=900000, status="retired")
    insert_asset(store, "IDLE-1", south, tool, replacement_cents=36500)
    new = insert_asset(store, "NEW-1", north, power, replacement_cents=365000)
    store.connection.execute(
        "UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (new,)
    )

    hire_span(store, 1, customer, [gen1], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
        insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
    insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
    insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded
    insert_payment(store, customer, 1, "writeoff", 3000, "2026-02-08T09:00:00Z")
    insert_payment(store, customer, 1, "payment", 777777, "2026-02-09T09:00:00Z")  # cash, ignored

    hire_span(store, 2, customer, [saw], "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z")
    for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
        insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

    # Shared hire: GEN-2 takes both odd cents (NORTH, earlier asset code).
    hire_span(store, 3, customer, [old, gen2], "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z")
    insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")
    insert_payment(store, customer, 3, "writeoff", 1001, "2026-01-06T09:00:00Z")

    # No lines: unattributed, never guessed onto an asset.
    hire_span(store, 4, customer, [], "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z")
    insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")
    insert_payment(store, customer, 4, "writeoff", 777, "2026-03-06T09:00:00Z")

    maintenance_span(store, gen1, "2026-02-10T09:00:00Z", "2026-02-11T09:00:00Z", "done", 5000)
    maintenance_span(store, gen1, "2026-03-10T09:00:00Z", "2026-03-11T09:00:00Z", "scheduled", 9999)
    maintenance_span(store, saw, "2026-01-10T09:00:00Z", "2026-01-11T09:00:00Z", "done", 10000)
    maintenance_span(store, old, "2026-01-12T09:00:00Z", "2026-01-13T09:00:00Z", "done", 7000)
    return store


ASSET_METRICS: tuple[Metric, ...] = (
    Metric(
        "profit",
        _seed_profit,
        asset_profit_trend_report,
        asset_profit_trend,
        asset_profit_trend_rows,
        TREND_START,
        TREND_MAY_END,
        (
            Case(
                "economic_profit_slope_and_direction_exact",
                True,
                (
                    Report("report", read_only=True, life_years=1),
                    At("report"),
                    F(life_years=1),
                    At("report.months"),
                    M(month=["2026-01", "2026-02", "2026-03", "2026-04"]),
                    RowsFields(
                        "report.assets",
                        ("rank", "asset_code"),
                        [
                            (1, "SAW-1"),
                            (2, "GEN-2"),
                            (3, "OLD-1"),
                            (4, "IDLE-1"),
                            (5, "GEN-1"),
                            (6, "NEW-1"),
                        ],
                    ),
                    At("report.assets.GEN-1.months"),
                    M(depreciation_cents=[31000, 28000, 31000, 30000]),
                    M(writeoff_cents=[0, 3000, 0, 0]),
                    M(operating_profit_cents=[10000, 12000, 30000, 40000]),
                    M(profit_cents=[(-21000), (-16000), (-1000), 10000]),
                    M(cumulative_profit_cents=[(-21000), (-37000), (-38000), (-28000)]),
                    At("report.assets.GEN-1"),
                    F(operating_profit_cents=92000, depreciation_cents=120000),
                    F(profit_cents=(-28000), band="loss_making"),
                    F(reasons=["loss_making", "depreciation_heavy", "writeoffs_present"]),
                    F(direction="improving", slope_cents_per_month=10800.0, momentum_cents=46000),
                    F(peak_month="2026-04", trough_month="2026-01", margin_percent=(-28.0)),
                    F(operating_margin_percent=92.0),
                    At("report.assets.SAW-1.months"),
                    M(profit_cents=[14500, 16000, 4500, (-5000)]),
                    At("report.assets.SAW-1"),
                    F(profit_cents=30000, band="profitable", direction="declining"),
                    F(slope_cents_per_month=(-7000.0), reasons=["declining"]),
                    At("report.assets.GEN-2.months.0"),
                    F(net_revenue_cents=5001, writeoff_cents=501),
                    At("report.assets.GEN-2"),
                    F(profit_cents=4500, direction="insufficient_data"),
                    Is("report.assets.OLD-1.depreciation_excluded", True),
                    At("report.assets.OLD-1"),
                    F(depreciation_cents=0, profit_cents=(-2500)),
                    At("report.assets.IDLE-1.months"),
                    M(profit_cents=[(-3100), (-2800), (-3100), (-3000)]),
                    At("report.assets.IDLE-1"),
                    F(band="no_revenue", reasons=["no_revenue", "loss_making", "idle_capital"]),
                    F(direction="insufficient_data"),
                    Is("report.assets.IDLE-1.peak_month", None),
                    At("report.assets.NEW-1.months"),
                    M(depreciation_cents=[0, 14000, 31000, 30000]),
                    At("report.assets.NEW-1"),
                    F(profit_cents=(-75000)),
                ),
            ),
            Case(
                "fleet_reconciles_with_unattributed",
                True,
                (
                    Report("report", life_years=1),
                    At("report.fleet_months"),
                    M(net_revenue_cents=[60001, 57777, 49223, 50000]),
                    M(writeoff_cents=[1001, 3000, 777, 0]),
                    M(depreciation_cents=[49600, 58800, 80600, 78000]),
                    M(operating_profit_cents=[42000, 49777, 48446, 50000]),
                    M(profit_cents=[(-7600), (-9023), (-32154), (-28000)]),
                    M(unattributed_net_revenue_cents=[0, 7777, (-777), 0]),
                    M(unattributed_writeoff_cents=[0, 0, 777, 0]),
                    M(active_asset_count=[4, 2, 2, 2]),
                    At("report.totals"),
                    F(asset_count=6, active_asset_count=4, depreciation_excluded_count=1),
                    F(gross_revenue_cents=222778, credits_cents=5777, net_revenue_cents=217001),
                    F(maintenance_cents=22000, writeoff_cents=4778, depreciation_cents=267000),
                    F(operating_profit_cents=190223, profit_cents=(-76777)),
                    F(unattributed_net_revenue_cents=7000, unattributed_writeoff_cents=777),
                    F(out_of_scope_profit_cents=0),
                    DirectionCounts(improving=1, stable=0, declining=1, insufficient_data=4),
                    SumPathsEq(
                        (
                            ("sum", 1, "report.assets", "profit_cents"),
                            (1, "report.totals.unattributed_net_revenue_cents"),
                            (-1, "report.totals.unattributed_writeoff_cents"),
                        ),
                        _path("report.totals.profit_cents"),
                    ),
                ),
            ),
            Case(
                "filter_limit_single_and_rows",
                True,
                (
                    Report("north", life_years=1, depot_code="NORTH"),
                    At("north.assets"),
                    M(asset_code=["GEN-2", "OLD-1", "GEN-1", "NEW-1"]),
                    SumPathsEq(
                        (
                            (1, "north.totals.net_revenue_cents"),
                            (1, "north.totals.out_of_scope_net_revenue_cents"),
                        ),
                        217001,
                    ),
                    SumPathsEq(
                        (
                            (1, "north.totals.writeoff_cents"),
                            (1, "north.totals.out_of_scope_writeoff_cents"),
                        ),
                        4778,
                    ),
                    SumPathsEq(
                        (
                            (1, "north.totals.profit_cents"),
                            (1, "north.totals.out_of_scope_profit_cents"),
                        ),
                        (-76777),
                    ),
                    At("north.totals"),
                    F(out_of_scope_depreciation_cents=72000),
                    Helper(assert_unknown_trend_filters, ("depot", "category")),
                    BindHelper(
                        "limited",
                        assert_trend_limited,
                        ("assets", "asset_code", ["SAW-1", "GEN-2"]),
                        life_years=1,
                        limit=2,
                        totals={"profit_cents": (-76777)},
                    ),
                    SingleCheck("GEN-1", 5, life_years=1, totals={"profit_cents": (-76777)}),
                    Raises(
                        NotFoundError,
                        "asset_not_found",
                        SINGLE,
                        (WORLD, "NOPE-1", ASSET_START, ASSET_END),
                    ),
                    Bind("rows", ROWS, (_path("limited"),)),
                    Len("rows", 8),
                    At("rows.0"),
                    F(asset_code="SAW-1", band="profitable"),
                    RowsSum("profit_cents", 34500),
                    ForeignRows(),
                ),
            ),
            Case(
                "partial_months_and_offset",
                True,
                (Helper(assert_profit_partial_offset, ("net_revenue_cents",), life_years=1),),
            ),
            Case(
                "empty_store",
                False,
                (
                    BindHelper("empty", assert_empty_trend, ("assets",), profit_cents=0),
                    CallEq(ROWS, (_path("empty"),), []),
                ),
            ),
            Case(
                "validation",
                True,
                (
                    Call(
                        assert_trend_validation,
                        (REPORT, WORLD, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z"),
                        option=("life_years", (0, 101, True, (10**5000))),
                        microsecond=True,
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

# --- customer_profit: Customer profit trend: exact months, direct costs and direction. ---

_PROFIT_MONTHS = ("2026-01", "2026-02", "2026-03", "2026-04")


def _profit_hire(
    store: Store,
    rental_id: int,
    customer_id: int,
    asset_id: int,
    month: int,
    charge_cents: int,
) -> None:
    """One ten-day returned hire billed inside its month."""
    hire_span(
        store,
        rental_id,
        customer_id,
        [asset_id],
        f"2026-{month:02d}-01T00:00:00Z",
        f"2026-{month:02d}-11T00:00:00Z",
    )
    insert_charge(store, rental_id, "rental", charge_cents, f"2026-{month:02d}-05T09:00:00Z")


def _profit_by_code(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["customer_code"]: row for row in report["customers"]}


def _profit_seed(store, _window):
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    asset = insert_asset(store, "GEN-1", depot, category, replacement_cents=365000)
    alpha = insert_customer(store, "ALPHA")
    for index, amount in enumerate((10000, 20000, 30000, 40000), start=1):
        _profit_hire(store, index, alpha, asset, index, amount)
    insert_charge(store, 2, "damage", 5000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "damage", -5000, "2026-02-07T09:00:00Z")
    insert_payment(store, alpha, 1, "writeoff", 1000, "2026-01-20T09:00:00Z")
    beta = insert_customer(store, "BETA")
    for index, amount in enumerate((40000, 30000, 20000, 10000), start=1):
        _profit_hire(store, 10 + index, beta, asset, index, amount)
    gamma = insert_customer(store, "GAMMA")
    for index in range(1, 5):
        _profit_hire(store, 20 + index, gamma, asset, index, 20000)
    delta = insert_customer(store, "DELTA")
    _profit_hire(store, 31, delta, asset, 3, 5000)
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


def _profit_profit_months_direction_and_ranking_exact(world, _tmp_path, window, _params):
    START, END = window
    report = customer_profit_trend.customer_profit_trend_report(world, START, END)
    assert [month["month"] for month in report["months"]] == list(_PROFIT_MONTHS)
    assert all(month["complete"] for month in report["months"])
    assert [(row["rank"], row["customer_code"]) for row in report["customers"]] == [
        (1, "BETA"),
        (2, "ALPHA"),
        (3, "GAMMA"),
        (4, "ZETA"),
        (5, "EPSILON"),
        (6, "DELTA"),
    ]
    rows = _profit_by_code(report)

    alpha = rows["ALPHA"]
    assert_month_fields(alpha["months"], net_revenue_cents=[10000, 20000, 30000, 40000])
    assert [month["depreciation_cents"] for month in alpha["months"]] == [1000] * 4
    assert [month["writeoff_cents"] for month in alpha["months"]] == [1000, 0, 0, 0]
    assert_month_fields(alpha["months"], profit_cents=[8000, 19000, 29000, 39000])
    assert_month_fields(alpha["months"], cumulative_profit_cents=[8000, 27000, 56000, 95000])
    assert_month_fields(alpha["months"], change_cents=[None, 11000, 10000, 10000])
    assert_month_fields(alpha["months"], change_percent=[None, 137.5, 52.63, 34.48])
    assert_month_fields(alpha["months"], share_of_fleet_profit_percent=[12.12, 28.36, 46.03, 54.93])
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
    assert_month_fields(beta["months"], profit_cents=[39000, 29000, 19000, 9000])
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


def _profit_fleet_months_and_totals_reconcile(world, _tmp_path, window, _params):
    START, END = window
    report = customer_profit_trend.customer_profit_trend_report(world, START, END)
    assert_month_fields(report["months"], profit_cents=[66000, 67000, 63000, 71000])
    assert_month_fields(report["months"], net_revenue_cents=[70000, 70000, 75000, 75000])
    assert_month_fields(report["months"], margin_percent=[94.29, 95.71, 84.0, 94.67])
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
    assert_direction_counts(totals, improving=1, stable=1, declining=1, insufficient_data=3)

    # Customer months, fleet months and totals are the same cents.
    assert (
        sum(month["profit_cents"] for row in report["customers"] for month in row["months"])
        == totals["profit_cents"]
    )


def _profit_limit_filter_single_and_rows(world, _tmp_path, window, _params):
    START, END = window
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
    assert_rows_sum(rows, "profit_cents", 267000)
    assert rows[0]["customer_code"] == "BETA"
    assert rows[0]["month"] == "2026-01"
    with raises_code(ValidationError, "bad_report"):
        customer_profit_trend.customer_profit_trend_rows({"customers": "nope"})
    with raises_code(ValidationError, "bad_report"):
        customer_profit_trend.customer_profit_trend_rows({"customers": [{"months": ["nope"]}]})


def _profit_partial_months_and_offset_equivalence(world, _tmp_path, _window, _params):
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
        world, datetime(2026, 1, 1, 2, tzinfo=offset), datetime(2026, 5, 1, 2, tzinfo=offset)
    )
    assert shifted["totals"]["profit_cents"] == 267000
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"


def _profit_read_only_and_empty_store(store, _tmp_path, window, _params):
    START, END = window
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = customer_profit_trend.customer_profit_trend_report(store, START, END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after
    assert report["customers"] == []
    assert report["totals"]["profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert [month["profit_cents"] for month in report["months"]] == [0, 0, 0, 0]


def _profit_validation_matrix(world, _tmp_path, window, _params):
    START, END = window
    report = customer_profit_trend.customer_profit_trend_report
    assert_trend_validation(
        report,
        world,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        option=("life_years", (0, 101, True)),
    )
    with raises_code(ValidationError, "bad_int"):
        report(world, START, END, life_years=10**5000)
    with raises_code(NotFoundError, "customer_not_found"):
        report(world, START, END, customer_code="NOPE")


CUSTOMER_CASES: list[_TrendCase] = [
    *_metric_cases(
        "customer_profit",
        _profit_seed,
        (TREND_START, TREND_MAY_END),
        [
            (
                "profit_months_direction_and_ranking_exact",
                _profit_profit_months_direction_and_ranking_exact,
            ),
            ("fleet_months_and_totals_reconcile", _profit_fleet_months_and_totals_reconcile),
            ("limit_filter_single_and_rows", _profit_limit_filter_single_and_rows),
            (
                "partial_months_and_offset_equivalence",
                _profit_partial_months_and_offset_equivalence,
            ),
            ("read_only_and_empty_store", _profit_read_only_and_empty_store, None),
            ("validation_matrix", _profit_validation_matrix),
        ],
    ),
]


@pytest.mark.parametrize("case", CUSTOMER_CASES, ids=_case_id)
def test_customer_trend_table(case: _TrendCase, store: Store, tmp_path: Path) -> None:
    run_customer_case(case, store, tmp_path)


# --- kit scope ---

# --- profit: Kit profit trend: monthly profit after upkeep, wear and write-offs. ---


def seed_profit(store: Store) -> None:
    """Revenue world plus maintenance and write-offs, all exact.

    KIT-A net by month 20,001 / 8,000 / 15,000 / 41,000; KIT-B
    10,000 / 8,000 / 30,000 / 20,500 (the drill counts in both).
    Maintenance done: GEN-1 Jan 6,000 and Apr 5,000, DRILL-1 Feb
    3,000 (both kits), SAW-1 Mar 4,000 (no kit), GEN-2 Apr scheduled
    9,999 (excluded). Write-offs: rental 1 Jan 2,001 (KIT-A whole,
    drill share 1,000 to KIT-B), unlinked Feb 500, rental 3 Mar
    3,000 (KIT-B whole, drill share 1,500 to KIT-A). Depreciation
    at life 10: KIT-A replacement 1,020,000 gives 8,663 / 7,825 /
    8,663 / 8,384; KIT-B replacement 1,520,000 gives 12,910 /
    11,660 / 12,910 / 12,493.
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
    with store.transaction() as conn:
        conn.executemany(
            "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
            "cost_cents, created_at) VALUES (?, 'service', ?, ?, ?, ?, ?)",
            [
                (1, stamp(_month(1)), stamp(_month(1, 16)), "done", 6000, CREATED),
                (3, stamp(_month(2)), stamp(_month(2, 16)), "done", 3000, CREATED),
                (4, stamp(_month(3)), stamp(_month(3, 16)), "done", 4000, CREATED),
                (1, stamp(_month(4)), stamp(_month(4, 16)), "done", 5000, CREATED),
                (2, stamp(_month(4)), stamp(_month(4, 16)), "scheduled", 9999, CREATED),
            ],
        )
        conn.executemany(
            "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
            "VALUES (1, ?, 'writeoff', ?, ?)",
            [
                (1, 2001, stamp(_month(1))),
                (None, 500, stamp(_month(2))),
                (3, 3000, stamp(_month(3))),
            ],
        )


def _kit_profit_exact_monthly_profit_trend(store: Store, tmp_path: Path) -> None:
    seed_profit(store)
    with read_only(store):
        report = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END)
    assert report["life_years"] == 10
    assert report["window_seconds"] == 120 * 86400
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [m["month"] for m in kit_a["months"]] == ["2026-01", "2026-02", "2026-03", "2026-04"]
    assert all(m["complete"] for m in kit_a["months"])
    assert [m["net_cents"] for m in kit_a["months"]] == [20001, 8000, 15000, 41000]
    assert [m["maintenance_cents"] for m in kit_a["months"]] == [6000, 3000, 0, 5000]
    assert [m["depreciation_cents"] for m in kit_a["months"]] == [8663, 7825, 8663, 8384]
    assert [m["writeoff_cents"] for m in kit_a["months"]] == [2001, 0, 1500, 0]
    assert [m["direct_costs_cents"] for m in kit_a["months"]] == [16664, 10825, 10163, 13384]
    assert [m["profit_cents"] for m in kit_a["months"]] == [3337, -2825, 4837, 27616]
    assert [m["margin_percent"] for m in kit_a["months"]] == [16.68, -35.31, 32.25, 67.36]
    assert [m["cumulative_profit_cents"] for m in kit_a["months"]] == [3337, 512, 5349, 32965]
    assert [m["change_cents"] for m in kit_a["months"]] == [None, -6162, 7662, 22779]
    assert [m["change_percent"] for m in kit_a["months"]] == [None, -184.66, None, 470.93]
    assert kit_a["replacement_value_cents"] == 1020000
    assert kit_a["net_revenue_cents"] == 84001
    assert kit_a["maintenance_cents"] == 14000
    assert kit_a["maintenance_orders"] == 3
    assert kit_a["depreciation_cents"] == 33535
    assert kit_a["writeoff_cents"] == 3501
    assert kit_a["direct_costs_cents"] == 51036
    assert kit_a["profit_cents"] == 32965
    assert kit_a["margin_percent"] == 39.24
    assert kit_a["return_on_replacement_percent"] == 3.23
    assert kit_a["revenue_per_kit_day_cents"] == 700.01
    assert kit_a["profit_per_kit_day_cents"] == 274.71
    assert kit_a["band"] == "profitable"
    assert kit_a["active_month_count"] == 4
    assert kit_a["profitable_month_count"] == 3
    assert kit_a["loss_month_count"] == 1
    assert kit_a["mean_monthly_profit_cents"] == 8241.25
    assert kit_a["slope_cents_per_month"] == 8049.9
    assert kit_a["intercept_cents"] == -3833.6
    assert kit_a["direction"] == "improving"
    assert kit_a["first_half_profit_cents"] == 512
    assert kit_a["second_half_profit_cents"] == 32453
    assert kit_a["momentum_cents"] == 31941
    assert kit_a["momentum_percent"] == 6238.48
    assert kit_a["volatility_cents"] == 11548.63
    assert kit_a["peak_month"] == "2026-04"
    assert kit_a["peak_profit_cents"] == 27616
    assert kit_a["trough_month"] == "2026-02"
    assert kit_a["trough_profit_cents"] == -2825
    assert kit_a["growth_streak_months"] == 2
    assert kit_a["decline_streak_months"] == 1
    assert kit_a["flags"] == ["writeoff_present"]

    assert kit_b["rank"] == 2
    assert [m["net_cents"] for m in kit_b["months"]] == [10000, 8000, 30000, 20500]
    assert [m["maintenance_cents"] for m in kit_b["months"]] == [0, 3000, 0, 0]
    assert [m["depreciation_cents"] for m in kit_b["months"]] == [12910, 11660, 12910, 12493]
    assert [m["writeoff_cents"] for m in kit_b["months"]] == [1000, 0, 3000, 0]
    assert [m["profit_cents"] for m in kit_b["months"]] == [-3910, -6660, 14090, 8007]
    assert [m["cumulative_profit_cents"] for m in kit_b["months"]] == [-3910, -10570, 3520, 11527]
    assert [m["change_percent"] for m in kit_b["months"]] == [None, None, None, -43.17]
    assert kit_b["net_revenue_cents"] == 68500
    assert kit_b["direct_costs_cents"] == 56973
    assert kit_b["profit_cents"] == 11527
    assert kit_b["margin_percent"] == 16.83
    assert kit_b["return_on_replacement_percent"] == 0.76
    assert kit_b["profit_per_kit_day_cents"] == 96.06
    assert kit_b["slope_cents_per_month"] == 5650.1
    assert kit_b["intercept_cents"] == -5593.4
    assert kit_b["direction"] == "improving"
    assert kit_b["momentum_cents"] == 32667
    assert kit_b["momentum_percent"] is None  # first half lost money
    assert kit_b["volatility_cents"] == 8500.97
    assert kit_b["flags"] == ["writeoff_present", "mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["profit_cents"] == 0
    assert empty["margin_percent"] is None
    assert empty["direction"] == "insufficient_data"
    assert empty["peak_month"] is None
    assert empty["flags"] == ["empty"]
    assert all(m["profit_cents"] == 0 for m in empty["months"])

    fleet = report["fleet_months"]
    assert [m["net_cents"] for m in fleet] == [20001, 15000, 30999, 41000]
    assert [m["unattributed_net_cents"] for m in fleet] == [0, 0, 999, 0]
    assert [m["kit_attributed_net_cents"] for m in fleet] == [30001, 16000, 45000, 61500]
    assert [m["kit_maintenance_cents"] for m in fleet] == [6000, 6000, 0, 5000]
    assert [m["kit_depreciation_cents"] for m in fleet] == [21573, 19485, 21573, 20877]
    assert [m["kit_writeoff_cents"] for m in fleet] == [3001, 0, 4500, 0]
    assert [m["kit_profit_cents"] for m in fleet] == [-573, -9485, 18927, 35623]
    assert [m["cumulative_profit_cents"] for m in fleet] == [-573, -10058, 8869, 44492]
    assert [m["maintenance_cents"] for m in fleet] == [6000, 3000, 4000, 5000]
    assert [m["writeoff_cents"] for m in fleet] == [2001, 500, 3000, 0]
    assert [m["active_kits"] for m in fleet] == [2, 2, 2, 2]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["profitable_count"] == 2
    assert totals["improving_count"] == 2
    assert totals["insufficient_data_count"] == 1
    assert totals["window_gross_cents"] == 108000
    assert totals["window_net_cents"] == 107000
    assert totals["unattributed_net_cents"] == 999
    # Overlap: the drill counts in both kits, so attributed exceeds
    # the window net even though SAW-1 reaches no kit.
    assert totals["kit_attributed_net_cents"] == 152501
    assert totals["kit_maintenance_cents"] == 17000
    assert totals["kit_depreciation_cents"] == 83508
    assert totals["kit_writeoff_cents"] == 7501
    assert totals["kit_direct_costs_cents"] == 108009
    assert totals["kit_profit_cents"] == 44492
    assert totals["margin_percent"] == 29.17
    assert totals["window_maintenance_cents"] == 18000
    assert totals["window_writeoff_cents"] == 5501
    assert totals["unlinked_writeoff_cents"] == 500
    assert totals["fleet_slope_cents_per_month"] == 13700.0
    assert totals["fleet_direction"] == "improving"
    assert totals["fleet_mean_monthly_profit_cents"] == 11123.0
    assert totals["fleet_momentum_cents"] == 64608
    assert totals["fleet_volatility_cents"] == 17483.12
    assert totals["fleet_peak_month"] == "2026-04"
    assert totals["fleet_trough_month"] == "2026-02"


def _kit_profit_partial_months_silent_loss_and_life_years(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    # KIT-A whole in January only; silent months still bear wear.
    _kit_hire(store, 1, [1, 3], [("rental", 20000, _month(1, 20))])
    report = kit_profit_trend.kit_profit_trend_report(
        store, datetime(2026, 1, 15, tzinfo=UTC), datetime(2026, 3, 15, tzinfo=UTC)
    )
    kit_a = report["kits"][0]
    assert [m["complete"] for m in kit_a["months"]] == [False, True, False]
    assert [m["depreciation_cents"] for m in kit_a["months"]] == [4751, 7825, 3912]
    assert [m["profit_cents"] for m in kit_a["months"]] == [15249, -7825, -3912]
    assert kit_a["active_month_count"] == 1
    assert kit_a["direction"] == "insufficient_data"
    assert kit_a["slope_cents_per_month"] == -9580.5
    assert "silent_latest_month" in kit_a["flags"]
    kit_b = report["kits"][1]
    assert [m["profit_cents"] for m in kit_b["months"]] == [2921, -11660, -5830]

    # Halving the life doubles January wear for KIT-A, to the cent.
    short = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END, life_years=5)
    assert short["kits"][0]["months"][0]["depreciation_cents"] == 17326
    assert short["life_years"] == 5


def _kit_profit_filter_limit_single_rows_and_retired(store: Store, tmp_path: Path) -> None:
    seed_profit(store)
    only_b = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END, kit_code="KIT-B")
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["kit_profit_cents"] == 11527
    assert only_b["totals"]["window_net_cents"] == 107000

    limited = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END, limit=1)
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["kit_profit_cents"] == 44492
    assert len(limited["fleet_months"]) == 4

    single = kit_profit_trend.kit_profit_trend(store, "KIT-B", MAY_START, MAY_END)
    assert single["rank"] == 2
    assert single["profit_cents"] == 11527
    assert single["starts_at"] == "2026-01-01T00:00:00Z"
    assert single["life_years"] == 10

    report = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END)
    rows = kit_profit_trend.kit_profit_trend_rows(report)
    assert len(rows) == 12
    assert rows[0]["kit_code"] == "KIT-A"
    assert rows[0]["month"] == "2026-01"
    assert rows[0]["profit_cents"] == 3337
    assert rows[0]["cumulative_profit_cents"] == 3337
    assert rows[0]["change_cents"] is None
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    assert_rows_sum(rows, "profit_cents", 44492)
    assert_trend_rows_refuse_foreign(
        kit_profit_trend.kit_profit_trend_rows, "kits", "kit_code", "KIT-A"
    )

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_profit_trend.kit_profit_trend(store, "KIT-B", MAY_START, MAY_END)
    assert kit_b["has_unrentable_component"] is True
    assert "has_unrentable_component" in kit_b["flags"]
    assert kit_b["profit_cents"] == 11527


def _kit_profit_empty_store_and_offset_equivalence(store: Store, tmp_path: Path) -> None:
    report = kit_profit_trend.kit_profit_trend_report(store, MAY_START, MAY_END)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["kit_profit_cents"] == 0
    assert report["totals"]["margin_percent"] is None
    assert report["totals"]["fleet_direction"] == "insufficient_data"
    assert all(m["profit_cents"] == 0 for m in report["fleet_months"])

    seed_profit(store)
    assert_trend_offset_exact(
        kit_profit_trend.kit_profit_trend_report,
        store,
        MAY_START,
        MAY_END,
        "2026-01-01T02:00:00+02:00",
        "2026-05-01T02:00:00+02:00",
        "2026-01-01T00:00:00Z",
    )


def _kit_profit_validation_matrix(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    assert_trend_validation(
        kit_profit_trend.kit_profit_trend_report,
        store,
        "2026-01-01T00:00:00Z",
        "2026-05-01T00:00:00Z",
        option=("life_years", (0, 101, True, 10**5000)),
    )
    assert_trend_unknown(
        store,
        MAY_START,
        MAY_END,
        "KIT-Z",
        single=kit_profit_trend.kit_profit_trend,
        entity="kit",
        report=kit_profit_trend.kit_profit_trend_report,
        filters=("kit",),
    )
    with raises_code(ValidationError, "bad_code"):
        kit_profit_trend.kit_profit_trend(store, "not a kit!", MAY_START, MAY_END)


KIT_METRIC = (
    "profit",
    seed_profit,
    (
        (False, _kit_profit_exact_monthly_profit_trend),
        (False, _kit_profit_partial_months_silent_loss_and_life_years),
        (False, _kit_profit_filter_limit_single_rows_and_retired),
        (False, _kit_profit_empty_store_and_offset_equivalence),
        (False, _kit_profit_validation_matrix),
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

# --- profit --------------------------------------------------------------
# Category and depot profit trend: exact monthly profit, trend and ranking.
#
# One parametrized suite per scope; the seeded world and every expected
# number are the ones the two single-scope suites asserted.

PROFIT_START = datetime(2026, 1, 1, tzinfo=timezone.utc)

PROFIT_END_BY_SCOPE = {
    "category": datetime(2026, 4, 1, tzinfo=timezone.utc),
    "depot": datetime(2026, 5, 1, tzinfo=timezone.utc),
}

PROFIT_SCOPES = trend_scopes(
    (category_profit_trend_report, category_profit_trend, category_profit_trend_rows),
    (depot_profit_trend_report, depot_profit_trend, depot_profit_trend_rows),
)


def _scoped_profit_by_code(
    report: dict[str, Any], scope: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    return {row[scope["code"]]: row for row in report[scope["entries"]]}


def _seed_profit_world(store: Store, scope: dict[str, Any], check_name: str) -> Store:
    # The category partial-months case seeds its own bare store, as the
    # single-scope suite did; the depot case reads the seeded world.
    if scope["name"] == "category" and "partial" in check_name:
        return store
    north, south = insert_depots(store, "NORTH", "SOUTH")
    if scope["name"] == "category":
        power, tool = insert_categories(store, "POWER", "TOOL")
        insert_category(store, "EMPTY")
    else:
        insert_depot(store, "EAST", active=0)
        power = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    if scope["name"] == "category":
        # Replacement values are exact multiples of a 10-year daily charge:
        # GEN-1 1,000/day and DRILL-1 200/day, in service from 2026-01-01.
        gen = insert_asset(store, "GEN-1", north, power, replacement_cents=3650000)
        drill = insert_asset(store, "DRILL-1", south, tool, replacement_cents=730000)

        # January cross-category hire: 30,001 splits with the remainder
        # cent to the power line by depot then asset code (GEN-1, NORTH).
        insert_returned_rental(
            store,
            1,
            customer,
            [gen, drill],
            checked_out_at="2026-01-05T09:00:00Z",
            due_at="2026-01-09T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 1, "rental", 30001, "2026-01-05T09:00:00Z")
        # February generator hire; March drill hire.
        insert_returned_rental(
            store,
            2,
            customer,
            [gen],
            checked_out_at="2026-02-03T09:00:00Z",
            due_at="2026-02-05T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 2, "rental", 20000, "2026-02-03T09:00:00Z")
        insert_returned_rental(
            store,
            3,
            customer,
            [drill],
            checked_out_at="2026-03-04T09:00:00Z",
            due_at="2026-03-08T09:00:00Z",
            deposit_held_cents=50000,
        )
        insert_charge(store, 3, "rental", 31000, "2026-03-04T09:00:00Z")
        insert_charge(store, 3, "rental", 888888, "2026-04-01T00:00:00Z")  # excluded
        # March no-line rental revenue and a write-off: unattributed.
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-03-10T09:00:00Z",
            due_at="2026-03-11T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 4, "other", 777, "2026-03-10T09:00:00Z")
        insert_payment(store, customer, 1, "writeoff", 2000, "2026-03-20T09:00:00Z")
        insert_payment(store, customer, 1, "deposit", 50000, "2026-01-05T09:00:00Z")

        insert_maintenance_order(
            store, gen, "2026-01-12T09:00:00Z", "done", 7000, ends_at="2026-01-13T09:00:00Z"
        )
        insert_maintenance_order(
            store, drill, "2026-02-12T09:00:00Z", "done", 3000, ends_at="2026-02-13T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen, "2026-02-12T09:00:00Z", "scheduled", 999, ends_at="2026-02-13T09:00:00Z"
        )
    else:
        gen = insert_asset(store, "GEN-1", north, power)
        gen2 = insert_asset(store, "GEN-2", north, power)
        saw = insert_asset(store, "SAW-1", south, power)

        insert_returned_rental(
            store,
            1,
            customer,
            [gen],
            checked_out_at="2026-01-02T09:00:00Z",
            due_at="2026-04-09T09:00:00Z",
            deposit_held_cents=0,
        )
        for month, amount in ((1, 10000), (2, 20000), (3, 30000), (4, 40000)):
            insert_charge(store, 1, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")
        insert_charge(store, 1, "damage", 5000, "2026-02-06T09:00:00Z")
        insert_charge(store, 1, "damage", -5000, "2026-02-07T09:00:00Z")
        insert_charge(store, 1, "rental", 999999, "2025-12-31T23:59:59Z")  # before
        insert_charge(store, 1, "rental", 888888, "2026-05-01T00:00:00Z")  # end excluded

        insert_returned_rental(
            store,
            2,
            customer,
            [saw],
            checked_out_at="2026-01-02T09:00:00Z",
            due_at="2026-04-09T09:00:00Z",
            deposit_held_cents=0,
        )
        for month, amount in ((1, 40000), (2, 30000), (3, 20000), (4, 10000)):
            insert_charge(store, 2, "rental", amount, f"2026-{month:02d}-05T09:00:00Z")

            # Shared hire: NORTH takes the odd cent (earlier depot code).
        insert_returned_rental(
            store,
            3,
            customer,
            [saw, gen2],
            checked_out_at="2026-01-03T09:00:00Z",
            due_at="2026-01-09T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 3, "rental", 10001, "2026-01-05T09:00:00Z")

        # No lines: unattributed, never guessed onto a depot.
        insert_returned_rental(
            store,
            4,
            customer,
            [],
            checked_out_at="2026-02-02T09:00:00Z",
            due_at="2026-02-09T09:00:00Z",
            deposit_held_cents=0,
        )
        insert_charge(store, 4, "rental", 7777, "2026-02-05T09:00:00Z")
        insert_charge(store, 4, "rental", -777, "2026-03-05T09:00:00Z")

        insert_maintenance_order(
            store, gen, "2026-02-10T09:00:00Z", "done", 5000, ends_at="2026-02-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen, "2026-03-10T09:00:00Z", "scheduled", 9999, ends_at="2026-03-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, saw, "2026-01-10T09:00:00Z", "done", 10000, ends_at="2026-01-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, saw, "2026-04-10T09:00:00Z", "in_progress", 2000, ends_at="2026-04-11T09:00:00Z"
        )
        insert_maintenance_order(
            store, gen2, "2026-04-10T09:00:00Z", "cancelled", 7777, ends_at="2026-04-11T09:00:00Z"
        )

        # Write-offs name a customer: unattributed. Cash payments never appear.
        insert_payment(store, customer, 1, "writeoff", 3000, "2026-02-15T09:00:00Z")
        insert_payment(store, customer, 1, "payment", 99999, "2026-01-15T09:00:00Z")
        insert_payment(store, customer, 1, "writeoff", 4444, "2025-12-15T09:00:00Z")
    return store


def _check_profit_exact_monthly_profit_and_trend(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "depot":
        before = audit_count(world)
    report = scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
    if scope["name"] == "category":
        assert report["starts_at"] == "2026-01-01T00:00:00Z"
        assert report["ends_at"] == "2026-04-01T00:00:00Z"
        assert report["life_years"] == 10
        assert [month["month"] for month in report["months"]] == ["2026-01", "2026-02", "2026-03"]
        assert all(month["complete"] for month in report["months"])
        assert [(row["rank"], row[scope["code"]]) for row in report[scope["entries"]]] == [
            (1, "TOOL"),
            (2, "EMPTY"),
            (3, "unattributed"),
            (4, "POWER"),
        ]
    else:
        assert audit_count(world) == before  # read-only
        assert_month_fields(report["months"], month=["2026-01", "2026-02", "2026-03", "2026-04"])
        assert all(s["complete"] for s in report["months"])
        assert [(r["rank"], r[scope["code"]]) for r in report[scope["entries"]]] == [
            (1, "NORTH"),
            (2, "SOUTH"),
            (3, "unattributed"),
            (4, "EAST"),
        ]
    rows = _scoped_profit_by_code(report, scope)
    if scope["name"] == "category":
        first = rows["POWER"]
        assert [month["net_revenue_cents"] for month in first["months"]] == [15001, 20000, 0]
        assert [month["maintenance_cents"] for month in first["months"]] == [7000, 0, 0]
        assert [month["depreciation_cents"] for month in first["months"]] == [31000, 28000, 31000]
        assert [month["profit_cents"] for month in first["months"]] == [-22999, -8000, -31000]
        assert_month_fields(first["months"], cumulative_profit_cents=[-22999, -30999, -61999])
        assert [month["change_cents"] for month in first["months"]] == [None, 14999, -23000]
        assert first["net_revenue_cents"] == 35001
        assert first["maintenance_cents"] == 7000
        assert first["depreciation_cents"] == 90000
        assert first["profit_cents"] == -61999
        assert first["margin_percent"] == -177.13
        assert first["band"] == "loss_making"
        assert first["mean_monthly_profit_cents"] == -20666.33
        assert first["slope_cents_per_month"] == -4000.5
        assert first["intercept_cents"] == -16665.83
        assert first["direction"] == "declining"
        assert first["first_half_profit_cents"] == -22999
        assert first["second_half_profit_cents"] == -39000
        assert first["momentum_cents"] == -16001
        assert first["momentum_percent"] == -69.57
        assert first["peak_month"] == "2026-02"
        assert first["peak_profit_cents"] == -8000
        assert first["trough_month"] == "2026-03"
        assert first["trough_profit_cents"] == -31000
        assert first["profitable_month_count"] == 0
        assert first["loss_month_count"] == 3
        assert first["net_share_percent"] == 42.8
        assert first["profit_share_percent"] is None  # fleet profit is negative
        assert first["reasons"] == ["declining", "loss_making", "depreciation_heavy"]

        second = rows["TOOL"]
        assert [month["net_revenue_cents"] for month in second["months"]] == [15000, 0, 31000]
        assert [month["maintenance_cents"] for month in second["months"]] == [0, 3000, 0]
        assert [month["depreciation_cents"] for month in second["months"]] == [6200, 5600, 6200]
        assert [month["profit_cents"] for month in second["months"]] == [8800, -8600, 24800]
        assert second["net_revenue_cents"] == 46000
        assert second["profit_cents"] == 25000
        assert second["margin_percent"] == 54.35
        assert second["band"] == "strong"
        assert second["mean_monthly_profit_cents"] == 8333.33
        assert second["slope_cents_per_month"] == 8000.0
        assert second["intercept_cents"] == 333.33
        assert second["direction"] == "improving"
        assert second["momentum_cents"] == 7400
        assert second["momentum_percent"] == 84.09
        assert second["net_share_percent"] == 56.25
        assert second["reasons"] == ["volatile"]

        empty = rows["EMPTY"]
        assert [month["profit_cents"] for month in empty["months"]] == [0, 0, 0]
        assert empty["direction"] == "insufficient_data"
        assert empty["margin_percent"] is None
        assert empty["band"] == "no_revenue"
        assert empty["reasons"] == ["no_revenue", scope["empty_reason"]]

        unattributed = rows["unattributed"]
        assert [month["net_revenue_cents"] for month in unattributed["months"]] == [0, 0, 777]
        assert [month["writeoff_cents"] for month in unattributed["months"]] == [0, 0, 2000]
        assert [month["profit_cents"] for month in unattributed["months"]] == [0, 0, -1223]
        assert unattributed["direction"] == "insufficient_data"
        assert unattributed["reasons"] == ["loss_making", "writeoffs_unattributed"]
    else:
        first = rows["NORTH"]
        assert [m["net_revenue_cents"] for m in first["months"]] == [15001, 20000, 30000, 40000]
        assert [m["maintenance_cents"] for m in first["months"]] == [0, 5000, 0, 0]
        assert_month_fields(first["months"], operating_profit_cents=[15001, 15000, 30000, 40000])
        assert_month_fields(
            first["months"], cumulative_operating_profit_cents=[15001, 30001, 60001, 100001]
        )
        assert first["gross_revenue_cents"] == 110001
        assert first["credits_cents"] == 5000
        assert first["net_revenue_cents"] == 105001
        assert first["gross_profit_cents"] == 100001
        assert first["operating_profit_cents"] == 100001
        assert first["committed_maintenance_cents"] == 9999  # memo, never subtracted
        assert first["rental_cents"] == 105001
        assert first["damage_cents"] == 0
        assert first["charge_count"] == 7
        assert first["operating_margin_percent"] == 95.24
        assert first["band"] == "strong"
        assert first["direction"] == "improving"
        assert first["slope_cents_per_month"] == 8999.7
        assert first["intercept_cents"] == 11500.7
        assert first["mean_monthly_operating_profit_cents"] == 25000.25
        assert first["first_half_operating_profit_cents"] == 30001
        assert first["second_half_operating_profit_cents"] == 70000
        assert first["momentum_cents"] == 39999
        assert first["momentum_percent"] == 133.33
        assert first["operating_profit_share_percent"] == 50.25
        assert first["first_half_share_percent"] == 30.07
        assert first["second_half_share_percent"] == 70.55
        assert first["share_change_points"] == 40.48
        assert first["peak_month"] == "2026-04"
        assert first["trough_month"] == "2026-02"
        assert first["growth_streak_months"] == 2
        assert first["reasons"] == []
        february = first["months"][1]
        assert february["operating_margin_percent"] == 75.0
        assert february["maintenance_share_percent"] == 25.0
        assert february["credit_rate_percent"] == 20.0
        assert february["share_of_fleet_operating_profit_percent"] == 30.13
        assert february["change_cents"] == -1

        second = rows["SOUTH"]
        assert_month_fields(second["months"], operating_profit_cents=[35000, 30000, 20000, 10000])
        assert second["net_revenue_cents"] == 105000
        assert second["maintenance_cents"] == 10000
        assert second["committed_maintenance_cents"] == 2000
        assert second["operating_profit_cents"] == 95000
        assert second["operating_margin_percent"] == 90.48
        assert second["direction"] == "declining"
        assert second["slope_cents_per_month"] == -8500.0
        assert second["intercept_cents"] == 36500.0
        assert second["momentum_cents"] == -35000
        assert second["momentum_percent"] == -53.85
        assert second["volatility_cents"] == 9601.43
        assert second["coefficient_of_variation_percent"] == 40.43
        assert second["decline_streak_months"] == 3
        assert second["share_change_points"] == -34.91
        assert second["reasons"] == ["declining", "share_falling"]

        stray = rows["unattributed"]
        assert [m["operating_profit_cents"] for m in stray["months"]] == [0, 4777, -777, 0]
        assert stray["net_revenue_cents"] == 7000
        assert stray["writeoff_cents"] == 3000
        assert stray["writeoff_count"] == 1
        assert stray["operating_profit_cents"] == 4000
        assert stray["direction"] == "declining"
        assert stray["slope_cents_per_month"] == -555.4
        assert stray["reasons"] == ["declining", "writeoffs_present", "share_falling", "volatile"]

        east = rows["EAST"]
        assert east["operating_profit_cents"] == 0
        assert east["band"] == "no_revenue"
        assert east["direction"] == "insufficient_data"
        assert east["operating_margin_percent"] is None
        assert east["reasons"] == ["no_revenue", "inactive_depot"]

        fleet = report["fleet_months"]
        assert [m["operating_profit_cents"] for m in fleet] == [50001, 49777, 49223, 50000]
        assert [m[scope["active_count"]] for m in fleet] == [2, 2, 2, 2]
        assert fleet[1]["operating_margin_percent"] == 86.15
        totals = report["totals"]
        assert totals[scope["count"]] == 3
        assert totals["entry_count"] == 4
        assert totals[scope["active_count"]] == 2
        assert totals["gross_revenue_cents"] == 222778
        assert totals["credits_cents"] == 5777
        assert totals["net_revenue_cents"] == 217001
        assert totals["maintenance_cents"] == 15000
        assert totals["committed_maintenance_cents"] == 11999
        assert totals["gross_profit_cents"] == 202001
        assert totals["writeoff_cents"] == 3000
        assert totals["operating_profit_cents"] == 199001
        assert totals["charge_count"] == 13
        assert totals["maintenance_order_count"] == 2
        assert totals["committed_maintenance_order_count"] == 2
        assert totals["writeoff_count"] == 1
        assert totals["rental_cents"] == 217001
        assert totals["unattributed_operating_profit_cents"] == 4000
        assert totals[scope["top"]] == "NORTH"
        assert_direction_counts(totals, improving=1, stable=0, declining=2, insufficient_data=1)
        # Depot rows plus unattributed reconcile to the fleet, every month.
        for index, month in enumerate(fleet):
            assert (
                sum(r["months"][index]["operating_profit_cents"] for r in report[scope["entries"]])
                == month["operating_profit_cents"]
            )


def _check_profit_single_filter_limit_and_rows(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        single = scope["trend"](world, "POWER", PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
        assert single["category"]["rank"] == 4
        assert single["category"]["profit_cents"] == -61999
        assert single["totals"]["profit_cents"] == -38222
        with raises_code(NotFoundError, scope["not_found"]):
            scope["trend"](world, "NOPE-1", PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])

        filtered = scope["report"](
            world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], category_code="TOOL"
        )
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["TOOL"]
        assert filtered[scope["entries"]][0]["rank"] == 1
        assert filtered["totals"]["profit_cents"] == -38222

        assert_trend_limited(
            scope["report"],
            world,
            PROFIT_START,
            PROFIT_END_BY_SCOPE[scope["name"]],
            scope["entries"],
            scope["code"],
            ["TOOL", "EMPTY"],
            limit=2,
            totals={"profit_cents": -38222},
        )

        report = scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
        rows = scope["rows"](report)
        assert len(rows) == 12
        assert rows[0][scope["code"]] == "TOOL"
    else:
        assert_trend_limited(
            scope["report"],
            world,
            PROFIT_START,
            PROFIT_END_BY_SCOPE[scope["name"]],
            scope["entries"],
            scope["code"],
            ["NORTH", "SOUTH"],
            limit=2,
            totals={"operating_profit_cents": 199001},
        )

        filtered = scope["report"](
            world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], depot_code="SOUTH"
        )
        assert [r[scope["code"]] for r in filtered[scope["entries"]]] == ["SOUTH"]
        assert filtered[scope["entries"]][0]["rank"] == 2  # fleet rank kept
        assert filtered["totals"]["operating_profit_cents"] == 199001

        assert_trend_single(
            scope["trend"],
            world,
            "unattributed",
            PROFIT_START,
            PROFIT_END_BY_SCOPE[scope["name"]],
            "depot",
            scope["code"],
            3,
            totals={"top_depot": "NORTH"},
        )

        rows = scope["rows"](
            scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
        )
        assert len(rows) == 16
        assert rows[0][scope["code"]] == "NORTH"
    assert rows[0]["month"] == "2026-01"
    if scope["name"] == "category":
        assert rows[0]["profit_cents"] == 8800
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: "nope"})
    else:
        assert rows[0]["operating_profit_cents"] == 15001
        assert sum(r["operating_profit_cents"] for r in rows) == 199001
        with raises_code(ValidationError, "bad_report"):
            scope["rows"]({scope["entries"]: [{scope["code"]: "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({})


def _check_profit_partial_months_are_not_scaled(
    store: Store, scope: dict[str, Any], world: Store
) -> None:
    if scope["name"] == "category":
        depot = insert_depot(store, "NORTH")
        category = insert_category(store, "POWER")
        insert_asset(store, "GEN-1", depot, category, replacement_cents=3650000)
        report = scope["report"](
            store,
            datetime(2026, 1, 15, tzinfo=timezone.utc),
            datetime(2026, 2, 15, tzinfo=timezone.utc),
        )
        assert [month["complete"] for month in report["months"]] == [False, False]
        first = report[scope["entries"]][0]
        # 17 January days then 14 February days at 1,000/day, no revenue.
        assert [month["depreciation_cents"] for month in first["months"]] == [17000, 14000]
        assert [month["profit_cents"] for month in first["months"]] == [-17000, -14000]
        assert first["profit_cents"] == -31000
    else:
        partial = scope["report"](
            world,
            datetime(2026, 1, 15, tzinfo=timezone.utc),
            datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        assert [s["complete"] for s in partial["months"]] == [False, True, True]
        # January charges/maintenance fall before the window; the shared hire too.
        assert partial["fleet_months"][0]["operating_profit_cents"] == 0
        offset = timezone(timedelta(hours=2))
        shifted = scope["report"](
            world,
            PROFIT_START.astimezone(offset),
            PROFIT_END_BY_SCOPE[scope["name"]].astimezone(offset),
        )
        assert (
            shifted["totals"]
            == scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])["totals"]
        )
        assert shifted["starts_at"] == "2026-01-01T00:00:00Z"
        # ISO text with an offset normalises the same way.
        text = scope["report"](world, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00")
        assert text["totals"] == shifted["totals"]


def _check_profit_fleet_months_and_totals_reconcile(world: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
    fleet = report["fleet_months"]
    assert [month["net_revenue_cents"] for month in fleet] == [30001, 20000, 31777]
    assert [month["maintenance_cents"] for month in fleet] == [7000, 3000, 0]
    assert [month["depreciation_cents"] for month in fleet] == [37200, 33600, 37200]
    assert [month["profit_cents"] for month in fleet] == [-14199, -16600, -7423]
    assert [month["cumulative_profit_cents"] for month in fleet] == [-14199, -30799, -38222]
    assert [month[scope["active_count"]] for month in fleet] == [2, 2, 2]

    totals = report["totals"]
    assert totals[scope["count"]] == 3
    assert totals["entry_count"] == 4
    assert totals["month_count"] == 3
    assert totals["net_revenue_cents"] == 81778
    assert totals["maintenance_cents"] == 10000
    assert totals["depreciation_cents"] == 108000
    assert totals["writeoff_cents"] == 2000
    assert totals["direct_cost_cents"] == 120000
    assert totals["profit_cents"] == -38222
    assert totals["margin_percent"] == -46.74
    assert totals["band"] == "loss_making"
    assert totals["capital_cents"] == 4380000
    assert totals["profitable_category_count"] == 1
    assert totals["loss_making_category_count"] == 1
    assert totals["unattributed_profit_cents"] == -1223
    assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=2)
    assert totals[scope["top"]] == "TOOL"
    for key in ("net_revenue_cents", "maintenance_cents", "depreciation_cents", "profit_cents"):
        assert sum(row[key] for row in report[scope["entries"]]) == totals[key]
        assert sum(month[key] for month in fleet) == totals[key]


def _check_profit_offset_text_and_read_only(world: Store, scope: dict[str, Any]) -> None:
    before = audit_count(world)
    report = scope["report"](world, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert report["totals"]["profit_cents"] == -38222
    assert audit_count(world) == before


def _check_profit_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
    assert report[scope["entries"]] == []
    if scope["name"] == "category":
        assert [month["profit_cents"] for month in report["fleet_months"]] == [0, 0, 0]
        assert report["totals"]["profit_cents"] == 0
        assert report["totals"]["margin_percent"] is None
    else:
        assert report["totals"]["operating_profit_cents"] == 0
    assert report["totals"][scope["top"]] is None
    if scope["name"] == "depot":
        assert [m["operating_profit_cents"] for m in report["fleet_months"]] == [0, 0, 0, 0]
        with raises_code(NotFoundError, scope["not_found"]):
            scope["report"](
                store, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], depot_code="unattributed"
            )


def _check_profit_validation(world: Store, scope: dict[str, Any]) -> None:
    if scope["name"] == "category":
        report = scope["report"]
        with raises_code(ValidationError, "bad_window"):
            report(world, PROFIT_END_BY_SCOPE[scope["name"]], PROFIT_START)
        with raises_code(ValidationError, "bad_window"):
            report(world, PROFIT_START, PROFIT_START)
        with raises_code(ValidationError, "bad_window"):
            report(world, PROFIT_START, PROFIT_START + timedelta(days=3661))
        with raises_code(ValidationError, "bad_time"):
            report(world, "2026-01-01T00:00:00.500Z", PROFIT_END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_time"):
            report(world, datetime(2026, 1, 1), PROFIT_END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_int"):
            report(world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=0)
        with raises_code(ValidationError, "bad_int"):
            report(world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=True)
        with raises_code(ValidationError, "bad_int"):
            report(world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=10**5000)
        with raises_code(ValidationError, "bad_int"):
            report(world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], life_years=0)
        with raises_code(ValidationError, "bad_int"):
            report(world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], life_years=51)
        with raises_code(ValidationError, "bad_code"):
            scope["trend"](world, "not a code", PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
    else:
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, PROFIT_END_BY_SCOPE[scope["name"]], PROFIT_START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, PROFIT_START, PROFIT_START)
        with raises_code(ValidationError, "bad_window"):
            scope["report"](world, PROFIT_START, PROFIT_START + timedelta(days=3661))
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, "2026-01-01T00:00:00.500Z", PROFIT_END_BY_SCOPE[scope["name"]])
        with raises_code(ValidationError, "bad_time"):
            scope["report"](
                world, datetime(2026, 1, 1), PROFIT_END_BY_SCOPE[scope["name"]]
            )  # naive
        with raises_code(ValidationError, "bad_time"):
            scope["report"](world, 10**5000, PROFIT_END_BY_SCOPE[scope["name"]])  # type: ignore[arg-type]

        with raises_code(ValidationError, "bad_time"):
            scope["report"](
                world,
                datetime(2026, 1, 1, tzinfo=OffsetlessTz()),
                PROFIT_END_BY_SCOPE[scope["name"]],
            )
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=0)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=True)
        with raises_code(ValidationError, "bad_int"):
            scope["report"](world, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]], limit=10**5000)
        assert_trend_unknown(
            world,
            PROFIT_START,
            PROFIT_END_BY_SCOPE[scope["name"]],
            "NOWHERE",
            single=scope["trend"],
            entity=scope["singular"],
            report=scope["report"],
            filters=("depot",),
        )


def _check_profit_writeoff_only_unattributed_row(store: Store, scope: dict[str, Any]) -> None:
    insert_depot(store, "NORTH")
    customer = insert_customer(store, "CUST-1")
    insert_returned_rental(
        store,
        1,
        customer,
        [],
        checked_out_at="2026-01-02T09:00:00Z",
        due_at="2026-01-09T09:00:00Z",
        deposit_held_cents=0,
    )
    insert_payment(store, customer, 1, "writeoff", 5000, "2026-02-15T09:00:00Z")
    report = scope["report"](store, PROFIT_START, PROFIT_END_BY_SCOPE[scope["name"]])
    rows = _scoped_profit_by_code(report, scope)
    assert rows["unattributed"]["operating_profit_cents"] == -5000
    assert rows["unattributed"]["band"] == "no_revenue"
    assert rows["unattributed"]["reasons"] == ["loss_making", "no_revenue", "writeoffs_present"]
    assert report["totals"]["operating_profit_cents"] == -5000
    assert report["totals"][scope["top"]] == "NORTH"


SCOPED_METRIC = _Metric(
    "profit",
    PROFIT_SCOPES,
    None,
    _seed_profit_world,
    (
        _Check("exact_monthly_profit_and_trend", _check_profit_exact_monthly_profit_and_trend),
        _Check("single_filter_limit_and_rows", _check_profit_single_filter_limit_and_rows),
        _Check("partial_months_are_not_scaled", _check_profit_partial_months_are_not_scaled),
        _Check(
            "fleet_months_and_totals_reconcile",
            _check_profit_fleet_months_and_totals_reconcile,
            cases=(("category",),),
        ),
        _Check(
            "offset_text_and_read_only",
            _check_profit_offset_text_and_read_only,
            cases=(("category",),),
        ),
        _Check("empty_store", _check_profit_empty_store),
        _Check("validation", _check_profit_validation),
        _Check(
            "writeoff_only_unattributed_row",
            _check_profit_writeoff_only_unattributed_row,
            cases=(("depot",),),
        ),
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


# Special (profit): own tiny asset for largest-remainder depreciation.
def test_depreciation_largest_remainder(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    category = insert_category(store, "POWER")
    insert_asset(store, "TINY-1", depot, category, replacement_cents=100)
    report = asset_profit_trend_report(
        store, TREND_START, datetime(2026, 4, 1, tzinfo=timezone.utc), life_years=1
    )
    asset = report["assets"][0]
    # Exact wear 8.49/7.67/8.49 rounds to 25; cents go to February's
    # largest remainder, then January on the tie.
    assert [m["depreciation_cents"] for m in asset["months"]] == [9, 8, 8]
    assert asset["depreciation_cents"] == 25
    assert asset["profit_cents"] == -25
