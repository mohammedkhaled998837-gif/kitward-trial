"""utilization trend tests: every scope in one file.

Moved verbatim from the four scope tables (asset, customer, kit,
scoped); same checks, same hand-calculated expected numbers.  Shared
machinery lives in trend_table_support.
"""

from __future__ import annotations

from trend_table_support import (
    AS_OF,
    ASSET_END,
    ASSET_START,
    DAY,
    REPORT,
    ROWS,
    SINGLE,
    STORE,
    TREND_APR_END_TEXT,
    TREND_START_TEXT,
    UTC,
    WEEK,
    WORLD,
    AllIs,
    AllTrue,
    Any,
    At,
    Bind,
    Call,
    Callable,
    Case,
    DirectionCounts,
    Eq,
    F,
    FetchOne,
    In,
    Is,
    IsNot,
    Len,
    M,
    Metric,
    NotFoundError,
    OffsetlessTz,
    Path,
    Raises,
    Report,
    RowsSum,
    SetOrder,
    Single,
    Store,
    SumEq,
    ValidationError,
    _call,
    _Check,
    _Metric,
    _path,
    _reservation,
    assert_counts,
    assert_direction_counts,
    assert_month_fields,
    assert_trend_rows_refuse_foreign,
    assert_trend_unknown,
    assert_trend_validation,
    asset_cases,
    asset_monthly_utilization,
    book_asset_span,
    category_utilization_trend,
    category_utilization_trend_report,
    category_utilization_trend_rows,
    datetime,
    depot_utilization_trend,
    depot_utilization_trend_report,
    depot_utilization_trend_rows,
    entry_codes,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_transfer,
    kit_cases,
    kit_utilization_trend,
    monthly_utilization_trend_report,
    monthly_utilization_trend_rows,
    pytest,
    raises_code,
    run_asset_case,
    run_kit_case,
    run_scoped_case,
    scoped,
    scoped_cases,
    seed_fleet,
    seed_scoped_utilization_world,
    set_asset_status,
    timedelta,
    timezone,
    trend_scopes,
    utilization_trend,
    utilization_trend_rows,
)

# --- asset scope ---


def _seed_utilization(store: Store) -> None:
    depot = insert_depot(store, "NORTH")
    power = insert_category(store, "POWER")
    lift = insert_category(store, "LIFT")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", depot, power)
    gen2 = insert_asset(store, "GEN-2", depot, power)
    gen_old = insert_asset(store, "GEN-OLD", depot, power, status="retired")
    lift1 = insert_asset(store, "LIFT-1", depot, lift, status="maintenance")
    lift2 = insert_asset(store, "LIFT-2", depot, lift)
    assert lift1 != lift2
    with store.transaction():
        # POWER week 1: GEN-1 all week, plus an overlapping second line
        # on the same asset (seconds merge, lines count both) and a
        # retired asset's booking that must leave both sides.
        book_asset_span(store, customer, gen1, "2026-02-02T00:00:00Z", "2026-02-09T00:00:00Z")
        book_asset_span(store, customer, gen1, "2026-02-04T00:00:00Z", "2026-02-06T00:00:00Z")
        book_asset_span(store, customer, gen_old, "2026-02-02T00:00:00Z", "2026-02-09T00:00:00Z")
        # POWER week 2: both rentable assets all week.
        book_asset_span(store, customer, gen1, "2026-02-09T00:00:00Z", "2026-02-16T00:00:00Z")
        book_asset_span(
            store,
            customer,
            gen2,
            "2026-02-09T00:00:00Z",
            "2026-02-16T00:00:00Z",
            status="fulfilled",
        )
        # POWER week 3: GEN-1 for 3.5 days.
        book_asset_span(store, customer, gen1, "2026-02-16T00:00:00Z", "2026-02-19T12:00:00Z")
        # POWER week 4: only unheld statuses.
        for status in ("draft", "cancelled", "expired"):
            book_asset_span(
                store, customer, gen1, "2026-02-23T00:00:00Z", "2026-03-02T00:00:00Z", status=status
            )
        # LIFT-2 straddles the window start: one clipped day inside.
        # A hire ending exactly at the window start touches, not counts.
        book_asset_span(store, customer, lift2, "2026-01-30T00:00:00Z", "2026-02-03T00:00:00Z")
        book_asset_span(store, customer, lift2, "2026-01-26T00:00:00Z", "2026-02-02T00:00:00Z")


def _seed_utilization2(store: Store) -> None:
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_depot(store, "EAST")
    power = insert_category(store, "POWER")
    tool = insert_category(store, "TOOL")
    insert_category(store, "EMPTY")
    customer = insert_customer(store, "CUST-1")
    gen1 = insert_asset(store, "GEN-1", north, power)
    gen2 = insert_asset(store, "GEN-2", north, power)
    drill = insert_asset(store, "DRILL-1", south, tool)
    new = insert_asset(store, "NEW-1", north, power)
    old = insert_asset(store, "OLD-1", north, power, status="retired")
    future = insert_asset(store, "FUTURE-1", north, power)
    with store.transaction() as conn:
        conn.execute("UPDATE assets SET created_at = '2026-02-15T00:00:00Z' WHERE id = ?", (new,))
        conn.execute(
            "UPDATE assets SET created_at = '2026-05-01T00:00:00Z' WHERE id = ?", (future,)
        )
    with store.transaction():
        book_asset_span(store, customer, gen1, TREND_START_TEXT, "2026-01-16T12:00:00Z")
        # Overlapping second line: seconds merge, lines count both.
        book_asset_span(store, customer, gen1, "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")
        book_asset_span(
            store,
            customer,
            gen1,
            "2026-02-01T00:00:00Z",
            "2026-02-15T00:00:00Z",
            status="fulfilled",
        )
        book_asset_span(store, customer, gen1, "2026-03-01T00:00:00Z", TREND_APR_END_TEXT)
        book_asset_span(
            store, customer, gen2, "2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z", status="draft"
        )
        book_asset_span(store, customer, drill, TREND_START_TEXT, "2026-02-01T00:00:00Z")
        book_asset_span(store, customer, drill, "2026-03-01T00:00:00Z", "2026-03-16T12:00:00Z")
        book_asset_span(store, customer, new, "2026-02-15T00:00:00Z", "2026-03-01T00:00:00Z")
        book_asset_span(store, customer, old, TREND_START_TEXT, "2026-02-01T00:00:00Z")
    insert_maintenance(
        store, gen1, datetime(2026, 2, 15, tzinfo=UTC), datetime(2026, 2, 22, tzinfo=UTC), "done"
    )
    insert_maintenance(
        store, gen2, datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 2, 1, tzinfo=UTC), "done"
    )
    insert_maintenance(
        store, gen1, datetime(2026, 3, 5, tzinfo=UTC), datetime(2026, 3, 6, tzinfo=UTC), "scheduled"
    )
    insert_transfer(
        store, gen2, datetime(2026, 2, 1, tzinfo=UTC), datetime(2026, 2, 8, tzinfo=UTC), "received"
    )
    # A transfer inside GEN-1's booked March attributes nothing.
    insert_transfer(
        store,
        gen1,
        datetime(2026, 3, 10, tzinfo=UTC),
        datetime(2026, 3, 12, tzinfo=UTC),
        "received",
    )
    insert_transfer(
        store, gen1, datetime(2026, 3, 20, tzinfo=UTC), datetime(2026, 3, 21, tzinfo=UTC), "planned"
    )


ASSET_METRICS: tuple[Metric, ...] = (
    Metric(
        "utilization",
        _seed_utilization,
        utilization_trend,
        None,
        utilization_trend_rows,
        None,
        None,
        (
            Case(
                "weekly_trend_is_exact",
                True,
                (
                    Bind("report", REPORT, (WORLD,), as_of=AS_OF, weeks=4),
                    At("report"),
                    F(window_start="2026-02-02T00:00:00Z", window_end="2026-03-02T00:00:00Z"),
                    F(weeks=4),
                    At("report.categories.POWER"),
                    F(fleet_size=2, excluded_assets=1),
                    At("report.categories.POWER.weeks"),
                    M(booked_seconds=[WEEK, (2 * WEEK), (WEEK // 2), 0]),
                    M(capacity_seconds=([(2 * WEEK)] * 4)),
                    M(utilization_percent=[50.0, 100.0, 25.0, 0.0]),
                    M(delta_percentage_points=[None, 50.0, (-75.0), (-25.0)]),
                    M(direction=[None, "up", "down", "down"], active_assets=[1, 2, 1, 0]),
                    M(reservation_lines=[2, 2, 1, 0]),
                    At("report.categories.POWER"),
                    F(booked_seconds=2116800, capacity_seconds=4838400),
                    F(utilization_percent=43.75, first_week_percent=50.0, last_week_percent=0.0),
                    F(change_percentage_points=(-50.0), direction="down"),
                    F(slope_percentage_points_per_week=(-22.5)),
                    F(peak_week_start="2026-02-09T00:00:00Z"),
                    F(trough_week_start="2026-02-23T00:00:00Z", idle_assets=0),
                    At("report.categories.LIFT"),
                    F(fleet_size=2),
                    At("report.categories.LIFT.weeks"),
                    M(booked_seconds=[86400, 0, 0, 0]),
                    At("report.categories.LIFT.weeks.0"),
                    F(utilization_percent=7.14),
                    At("report.categories.LIFT"),
                    F(booked_seconds=86400, utilization_percent=1.79, idle_assets=1),
                    At("report.categories.EMPTY"),
                    F(fleet_size=0),
                    Is("report.categories.EMPTY.utilization_percent", None),
                    Is("report.categories.EMPTY.change_percentage_points", None),
                    Is("report.categories.EMPTY.slope_percentage_points_per_week", None),
                    Is("report.categories.EMPTY.peak_week_start", None),
                    AllIs("report.categories.EMPTY.weeks", "utilization_percent", None),
                    At("report"),
                    F(
                        totals={
                            "fleet_size": 4,
                            "booked_seconds": 2203200,
                            "capacity_seconds": 9676800,
                            "utilization_percent": 22.77,
                            "idle_asset_count": 1,
                        }
                    ),
                ),
            ),
            Case(
                "idle_assets_and_threshold",
                True,
                (
                    Bind("report", REPORT, (WORLD,), as_of=AS_OF, weeks=4),
                    At("report"),
                    F(
                        idle_assets=[
                            {
                                "asset_code": "LIFT-1",
                                "asset_name": "Asset LIFT-1",
                                "category_code": "LIFT",
                                "depot_code": "NORTH",
                                "status": "maintenance",
                                "booked_seconds": 0,
                                "window_seconds": (4 * WEEK),
                                "utilization_percent": 0.0,
                                "last_booked_end": None,
                            }
                        ]
                    ),
                    Bind(
                        "widened", REPORT, (WORLD,), as_of=AS_OF, weeks=4, idle_threshold_percent=10
                    ),
                    At("widened.idle_assets"),
                    M(asset_code=["LIFT-1", "LIFT-2"]),
                    At("widened.idle_assets.1"),
                    F(booked_seconds=86400, utilization_percent=3.57),
                    F(last_booked_end="2026-02-03T00:00:00Z"),
                    At("widened.totals"),
                    F(idle_asset_count=2),
                ),
            ),
            Case(
                "category_filter_and_single_week",
                True,
                (
                    Bind("report", REPORT, (WORLD,), as_of=AS_OF, weeks=1, category_code="POWER"),
                    At("report.categories"),
                    M(category_code=["POWER"]),
                    At("report.categories.0.weeks.0"),
                    F(week_start="2026-02-23T00:00:00Z"),
                    At("report.categories.0"),
                    F(utilization_percent=0.0, change_percentage_points=0.0, direction="flat"),
                    F(slope_percentage_points_per_week=0.0),
                    SetOrder("report.idle_assets", "asset_code", {"GEN-1", "GEN-2"}),
                    Raises(
                        NotFoundError,
                        "category_not_found",
                        REPORT,
                        (WORLD,),
                        as_of=AS_OF,
                        category_code="NOPE",
                    ),
                ),
            ),
            Case(
                "offset_anchor_and_read_only",
                True,
                (
                    FetchOne("before", "SELECT COUNT(*) AS n FROM audit_log"),
                    Bind("by_offset", REPORT, (WORLD,), as_of="2026-03-04T14:00:00+02:00", weeks=4),
                    Bind("by_utc", REPORT, (WORLD,), as_of=AS_OF, weeks=4),
                    Eq("by_offset", _path("by_utc")),
                    FetchOne("after", "SELECT COUNT(*) AS n FROM audit_log"),
                    IsNot("before", None),
                    IsNot("after", None),
                    At("before"),
                    F(n=_path("after.n")),
                ),
            ),
            Case(
                "rows_flatten_and_foreign_refusal",
                True,
                (
                    Bind("report", REPORT, (WORLD,), as_of=AS_OF, weeks=4, category_code="POWER"),
                    Bind("rows", ROWS, (_path("report"),)),
                    Len("rows", 4),
                    Eq(
                        "rows.1",
                        {
                            "category_code": "POWER",
                            "week_start": "2026-02-09T00:00:00Z",
                            "week_end": "2026-02-16T00:00:00Z",
                            "booked_seconds": (2 * WEEK),
                            "capacity_seconds": (2 * WEEK),
                            "utilization_percent": 100.0,
                            "delta_percentage_points": 50.0,
                            "direction": "up",
                            "active_assets": 2,
                            "reservation_lines": 2,
                        },
                    ),
                    Raises(ValidationError, "bad_report", ROWS, ({},)),
                    Raises(ValidationError, "bad_report", ROWS, ({"categories": "no"},)),
                    Raises(
                        ValidationError,
                        "bad_report",
                        ROWS,
                        ({"categories": [{"category_code": "X"}]},),
                    ),
                ),
            ),
            Case(
                "empty_store",
                False,
                (
                    Bind("report", REPORT, (STORE,), as_of=AS_OF, weeks=2),
                    At("report"),
                    F(categories=[], idle_assets=[]),
                    Is("report.totals.utilization_percent", None),
                    At("report.totals"),
                    F(fleet_size=0),
                ),
            ),
            Case(
                "validation_refusals_0",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), weeks=0),),
            ),
            Case(
                "validation_refusals_1",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), weeks=53),),
            ),
            Case(
                "validation_refusals_2",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), weeks=True),),
            ),
            Case(
                "validation_refusals_3",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), idle_threshold_percent=(-1)),),
            ),
            Case(
                "validation_refusals_4",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), idle_threshold_percent=101),),
            ),
            Case(
                "validation_refusals_5",
                False,
                (
                    Raises(
                        ValidationError, None, REPORT, (STORE,), as_of=datetime(2026, 3, 4, 12, 0)
                    ),
                ),
            ),
            Case(
                "validation_refusals_6",
                False,
                (
                    Raises(
                        ValidationError,
                        None,
                        REPORT,
                        (STORE,),
                        as_of=(AS_OF + timedelta(microseconds=1)),
                    ),
                ),
            ),
            Case(
                "validation_refusals_7",
                False,
                (
                    Raises(
                        ValidationError, None, REPORT, (STORE,), as_of="2026-03-04T12:00:00.500Z"
                    ),
                ),
            ),
            Case(
                "validation_refusals_8",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), as_of="not-a-time"),),
            ),
            Case(
                "validation_refusals_9",
                False,
                (Raises(ValidationError, None, REPORT, (STORE,), category_code="bad code!"),),
            ),
        ),
    ),
    Metric(
        "utilization2",
        _seed_utilization2,
        monthly_utilization_trend_report,
        asset_monthly_utilization,
        monthly_utilization_trend_rows,
        TREND_START_TEXT,
        TREND_APR_END_TEXT,
        (
            Case(
                "monthly_trend_is_exact",
                True,
                (
                    FetchOne("before", "SELECT COUNT(*) AS n FROM audit_log"),
                    Report("report"),
                    FetchOne("after", "SELECT COUNT(*) AS n FROM audit_log"),
                    IsNot("before", None),
                    IsNot("after", None),
                    At("before"),
                    F(n=_path("after.n")),
                    At("report.assets"),
                    M(asset_code=["GEN-1", "DRILL-1", "NEW-1", "GEN-2"]),
                    At("report.assets.GEN-1"),
                    F(rank=1),
                    At("report.assets.GEN-1.months"),
                    M(month=["2026-01", "2026-02", "2026-03"]),
                    AllTrue("report.assets.GEN-1.months", "complete"),
                    M(booked_seconds=[int(15.5 * DAY), (14 * DAY), (31 * DAY)]),
                    M(utilization_percent=[50.0, 50.0, 100.0]),
                    M(delta_percentage_points=[None, 0.0, 50.0], reservation_lines=[2, 1, 1]),
                    At("report.assets.GEN-1.months.1"),
                    F(maintenance_seconds=(7 * DAY), idle_seconds=(7 * DAY)),
                    At("report.assets.GEN-1.months.2"),
                    F(transfer_seconds=0),
                    At("report.assets.GEN-1"),
                    F(exposure_seconds=(90 * DAY), booked_seconds=int(60.5 * DAY)),
                    F(booked_days=60.5, utilization_percent=67.22, band="healthy"),
                    F(change_percentage_points=50.0, slope_percentage_points_per_month=25.0),
                    F(momentum_percentage_points=26.27, direction="improving"),
                    F(peak_month="2026-03", trough_month="2026-01"),
                    F(scheduled_maintenance_orders=1, planned_transfers=1),
                    At("report.assets.GEN-2"),
                    F(booked_seconds=0, maintenance_seconds=(31 * DAY)),
                    F(transfer_seconds=(7 * DAY), idle_seconds=(52 * DAY)),
                    F(utilization_percent=0.0, band="idle", direction="stable", idle_months=3),
                    F(longest_idle_streak_months=3),
                    F(reasons=["never_booked", "mostly_idle", "maintenance_heavy"]),
                    At("report.assets.DRILL-1.months"),
                    M(utilization_percent=[100.0, 0.0, 50.0]),
                    At("report.assets.DRILL-1"),
                    F(utilization_percent=51.67, change_percentage_points=(-50.0)),
                    F(slope_percentage_points_per_month=(-25.0)),
                    F(momentum_percentage_points=(-73.73), direction="declining"),
                    At("report.assets.NEW-1.months.0"),
                    F(exposure_seconds=0),
                    Is("report.assets.NEW-1.months.0.utilization_percent", None),
                    At("report.assets.NEW-1.months.1:"),
                    M(utilization_percent=[100.0, 0.0]),
                    At("report.assets.NEW-1"),
                    F(exposure_seconds=(45 * DAY), utilization_percent=31.11, band="moderate"),
                    F(slope_percentage_points_per_month=(-100.0)),
                    In("registered_mid_window", "report.assets.NEW-1.reasons"),
                    At("report.fleet_months"),
                    M(exposure_seconds=[(93 * DAY), (98 * DAY), (124 * DAY)]),
                    M(booked_seconds=[int(46.5 * DAY), (28 * DAY), int(46.5 * DAY)]),
                    M(utilization_percent=[50.0, 28.57, 37.5]),
                    M(delta_percentage_points=[None, (-21.43), 8.93], active_assets=[2, 2, 2]),
                    M(idle_assets=[1, 2, 2], reservation_lines=[3, 2, 2]),
                    At("report.totals"),
                    F(asset_count=4, excluded_retired_or_lost=1, excluded_not_in_service=1),
                    F(exposure_seconds=(315 * DAY), booked_seconds=(121 * DAY)),
                    F(maintenance_seconds=(38 * DAY), transfer_seconds=(7 * DAY)),
                    F(idle_seconds=(149 * DAY), utilization_percent=38.41),
                    At("report.totals.band_counts"),
                    F(high=0, healthy=2, moderate=1, low=0, idle=1, unrated=0),
                    DirectionCounts(improving=1, stable=1, declining=2, insufficient_data=0),
                    At("report.totals"),
                    F(best_asset="GEN-1", worst_asset="GEN-2"),
                    At("report.by_depot.NORTH"),
                    F(asset_count=3, monthly_utilization_percent=[25.0, 40.0, 33.33]),
                    At("report.by_depot.EAST"),
                    F(asset_count=0),
                    Is("report.by_depot.EAST.utilization_percent", None),
                    At("report.by_category.TOOL"),
                    F(monthly_utilization_percent=[100.0, 0.0, 50.0]),
                    SumEq(
                        "report.by_depot", "booked_seconds", _path("report.totals.booked_seconds")
                    ),
                    SumEq(
                        "report.by_category",
                        "booked_seconds",
                        _path("report.totals.booked_seconds"),
                    ),
                ),
            ),
            Case(
                "partial_months_filters_limit_and_single",
                True,
                (
                    Report("partial", window=("2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")),
                    At("partial.assets.GEN-1.months"),
                    M(complete=[False, False], exposure_seconds=[(17 * DAY), (14 * DAY)]),
                    M(utilization_percent=[8.82, 100.0]),
                    At("partial.assets.GEN-1"),
                    F(change_percentage_points=91.18),
                    Report("south", depot_code="SOUTH"),
                    At("south.assets"),
                    M(asset_code=["DRILL-1"]),
                    At("south.totals"),
                    F(asset_count=1),
                    At("south.by_depot"),
                    M(depot_code=["SOUTH"]),
                    Report("limited", limit=1),
                    At("limited.assets"),
                    M(asset_code=["GEN-1"]),
                    At("limited.totals"),
                    F(booked_seconds=(121 * DAY)),
                    Single("DRILL-1"),
                    At("single"),
                    F(rank=2, utilization_percent=51.67),
                    Single("OLD-1", var="retired"),
                    Is("retired.rank", None),
                    Is("retired.rentable", False),
                    At("retired"),
                    F(utilization_percent=34.44),
                    Bind("rows", ROWS, (_call(REPORT, WORLD, ASSET_START, ASSET_END),)),
                    Len("rows", 12),
                    RowsSum("booked_seconds", (121 * DAY)),
                    Raises(ValidationError, "bad_report", ROWS, ({"assets": "nope"},)),
                ),
            ),
            Case(
                "offset_equivalence_and_empty_store",
                True,
                (
                    Report(
                        "offset", window=("2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
                    ),
                    At("offset"),
                    F(starts_at=ASSET_START),
                    At("offset.totals"),
                    F(booked_seconds=(121 * DAY)),
                ),
            ),
            Case(
                "empty_store",
                False,
                (
                    Report("report"),
                    At("report"),
                    F(assets=[]),
                    At("report.totals"),
                    F(asset_count=0),
                    Is("report.totals.utilization_percent", None),
                    At("report.fleet_months"),
                    M(utilization_percent=[None, None, None]),
                    At("report"),
                    F(by_depot=[]),
                ),
            ),
            Case(
                "validation",
                True,
                (
                    Call(
                        assert_trend_validation,
                        (REPORT, WORLD, "2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z"),
                    ),
                    Raises(
                        NotFoundError,
                        "depot_not_found",
                        REPORT,
                        (WORLD, ASSET_START, ASSET_END),
                        depot_code="NOWHERE",
                    ),
                    Raises(
                        NotFoundError,
                        "category_not_found",
                        REPORT,
                        (WORLD, ASSET_START, ASSET_END),
                        category_code="NOWHERE",
                    ),
                    Raises(
                        NotFoundError,
                        "asset_not_found",
                        SINGLE,
                        (WORLD, "NOPE-1", ASSET_START, ASSET_END),
                    ),
                    Raises(
                        ValidationError,
                        "bad_time",
                        SINGLE,
                        (WORLD, "FUTURE-1", ASSET_START, ASSET_END),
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


# --- kit scope ---

# --- utilization: Kit utilization trend: weekly whole/partial seconds and slopes, exact. ---


KIT_WEEK = 7 * DAY


# Monday 2026-02-02 00:00 UTC; four complete weeks end 2026-03-02.
FIRST = datetime(2026, 2, 2, tzinfo=timezone.utc)


KIT_AS_OF = FIRST + timedelta(days=30)


def seed_utilization(store: Store) -> None:
    """KIT-A hired whole 1, 2, 3 then 4 days in successive weeks.

    GEN-1 (1) and DRILL-1 (3) go out together, so KIT-B (GEN-2 +
    DRILL-1) is partial for exactly the drill's days and GEN-2 (2)
    never moves.
    """
    seed_fleet(store, kits=True)
    for index, days in enumerate((1, 2, 3, 4)):
        start = FIRST + timedelta(days=7 * index)
        _reservation(store, index + 1, [1, 3], start, start + timedelta(days=days))


def _kit_utilization_exact_weekly_trend_and_slopes(store: Store, tmp_path: Path) -> None:
    seed_utilization(store)
    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, weeks=4)
    assert report["window_start"] == "2026-02-02T00:00:00Z"
    assert report["window_end"] == "2026-03-02T00:00:00Z"
    assert report["weeks"] == 4
    assert [kit["kit_code"] for kit in report["kits"]] == ["KIT-A", "KIT-B", "KIT-EMPTY"]

    kit_a, kit_b, empty = report["kits"]
    assert kit_a["rank"] == 1
    assert [week["week_start"] for week in kit_a["weeks"]] == [
        "2026-02-02T00:00:00Z",
        "2026-02-09T00:00:00Z",
        "2026-02-16T00:00:00Z",
        "2026-02-23T00:00:00Z",
    ]
    # Component-days 2, 4, 6, 8 of fourteen each week.
    assert [week["component_booked_seconds"] for week in kit_a["weeks"]] == [
        2 * DAY,
        4 * DAY,
        6 * DAY,
        8 * DAY,
    ]
    assert [week["utilization_percent"] for week in kit_a["weeks"]] == [14.29, 28.57, 42.86, 57.14]
    assert [week["delta_percentage_points"] for week in kit_a["weeks"]] == [
        None,
        14.29,
        14.29,
        14.29,
    ]
    assert [week["direction"] for week in kit_a["weeks"]] == [None, "up", "up", "up"]
    # Hired whole, so whole equals any and partial is zero.
    assert [week["whole_kit_seconds"] for week in kit_a["weeks"]] == [
        DAY,
        2 * DAY,
        3 * DAY,
        4 * DAY,
    ]
    assert [week["whole_kit_percent"] for week in kit_a["weeks"]] == [14.29, 28.57, 42.86, 57.14]
    assert all(week["partial_seconds"] == 0 for week in kit_a["weeks"])
    assert [week["idle_seconds"] for week in kit_a["weeks"]] == [6 * DAY, 5 * DAY, 4 * DAY, 3 * DAY]
    for week in kit_a["weeks"]:
        assert (
            week["whole_kit_seconds"] + week["partial_seconds"] + week["idle_seconds"] == KIT_WEEK
        )
    assert [week["whole_kit_reservations"] for week in kit_a["weeks"]] == [1, 1, 1, 1]
    assert [week["reservation_lines"] for week in kit_a["weeks"]] == [2, 2, 2, 2]
    assert kit_a["component_booked_seconds"] == 20 * DAY
    assert kit_a["component_capacity_seconds"] == 56 * DAY
    assert kit_a["utilization_percent"] == 35.71
    assert kit_a["whole_kit_seconds"] == 10 * DAY
    assert kit_a["whole_kit_percent"] == 35.71
    assert kit_a["first_week_percent"] == 14.29
    assert kit_a["last_week_percent"] == 57.14
    assert kit_a["change_percentage_points"] == 42.86
    assert kit_a["direction"] == "up"
    assert kit_a["slope_percentage_points_per_week"] == 14.29
    assert kit_a["whole_kit_slope_percentage_points_per_week"] == 14.29
    assert kit_a["trend"] == "improving"
    assert kit_a["peak_week_start"] == "2026-02-23T00:00:00Z"
    assert kit_a["trough_week_start"] == "2026-02-02T00:00:00Z"
    assert kit_a["active_weeks"] == 4
    assert kit_a["idle_weeks"] == 0
    assert kit_a["reasons"] == []

    # The drill counts again in KIT-B, always partial.
    assert kit_b["rank"] == 2
    assert [week["component_booked_seconds"] for week in kit_b["weeks"]] == [
        DAY,
        2 * DAY,
        3 * DAY,
        4 * DAY,
    ]
    assert [week["utilization_percent"] for week in kit_b["weeks"]] == [7.14, 14.29, 21.43, 28.57]
    assert kit_b["whole_kit_seconds"] == 0
    assert kit_b["partial_seconds"] == 10 * DAY
    assert kit_b["utilization_percent"] == 17.86
    assert kit_b["slope_percentage_points_per_week"] == 7.14
    assert kit_b["whole_kit_slope_percentage_points_per_week"] == 0.0
    assert kit_b["trend"] == "improving"
    assert kit_b["whole_kit_reservations"] == 0
    assert kit_b["partial_reservations"] == 4
    assert kit_b["reasons"] == ["never_whole", "mostly_partial"]

    assert empty["rank"] is None
    assert empty["empty"] is True
    assert empty["utilization_percent"] is None
    assert empty["slope_percentage_points_per_week"] is None
    assert empty["trend"] == "insufficient_data"
    assert empty["idle_weeks"] == 4
    assert empty["current_idle_streak_weeks"] == 4
    assert all(week["utilization_percent"] is None for week in empty["weeks"])

    fleet = report["fleet_weeks"]
    assert_month_fields(fleet, component_booked_seconds=[3 * DAY, 6 * DAY, 9 * DAY, 12 * DAY])
    assert [week["utilization_percent"] for week in fleet] == [10.71, 21.43, 32.14, 42.86]
    assert [week["active_kits"] for week in fleet] == [2, 2, 2, 2]

    totals = report["totals"]
    assert totals["kit_count"] == 3
    assert totals["empty_kit_count"] == 1
    assert totals["component_slots"] == 4
    assert totals["distinct_component_assets"] == 3
    assert totals["component_booked_seconds"] == 30 * DAY
    assert totals["component_capacity_seconds"] == 112 * DAY
    assert totals["utilization_percent"] == 26.79
    assert totals["whole_kit_seconds"] == 10 * DAY
    assert totals["partial_seconds"] == 10 * DAY
    assert totals["change_percentage_points"] == 32.14
    assert totals["slope_percentage_points_per_week"] == 10.71
    assert totals["improving_kit_count"] == 2
    assert totals["declining_kit_count"] == 0
    assert totals["insufficient_data_kit_count"] == 1
    assert totals["idle_latest_week_kit_count"] == 0


def _kit_utilization_declining_idle_streak_and_clipping(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    # Straddles the window start: two days land in week one, merged
    # with an overlapping line; then nothing. Drafts hold nothing.
    _reservation(store, 1, [1, 3], FIRST - timedelta(days=2), FIRST + timedelta(days=2))
    _reservation(store, 2, [1], FIRST + timedelta(days=1), FIRST + timedelta(days=3))
    _reservation(store, 3, [1, 3], FIRST + timedelta(days=7), FIRST + timedelta(days=14), "draft")
    _reservation(store, 4, [3], FIRST + timedelta(days=14), FIRST + timedelta(days=15), "cancelled")

    kit_a = kit_utilization_trend.kit_utilization_trend(store, "KIT-A", as_of=KIT_AS_OF, weeks=4)
    first, rest = kit_a["weeks"][0], kit_a["weeks"][1:]
    # GEN-1 merged days 0-3, DRILL-1 days 0-2: whole two, partial one.
    assert first["component_booked_seconds"] == 5 * DAY
    assert first["whole_kit_seconds"] == 2 * DAY
    assert first["partial_seconds"] == DAY
    assert first["idle_seconds"] == 4 * DAY
    assert first["reservation_lines"] == 3
    assert first["whole_kit_reservations"] == 1
    assert first["partial_reservations"] == 1
    assert all(week["any_component_seconds"] == 0 for week in rest)
    assert kit_a["first_week_percent"] == 35.71
    assert kit_a["last_week_percent"] == 0.0
    assert kit_a["change_percentage_points"] == -35.71
    assert kit_a["direction"] == "down"
    # Least squares over 35.71, 0, 0, 0 is -75/7 points per week.
    assert kit_a["slope_percentage_points_per_week"] == -10.71
    assert kit_a["trend"] == "declining"
    assert kit_a["active_weeks"] == 1
    assert kit_a["idle_weeks"] == 3
    assert kit_a["longest_idle_streak_weeks"] == 3
    assert kit_a["current_idle_streak_weeks"] == 3
    assert kit_a["reasons"] == ["declining", "idle_latest_week"]


def _kit_utilization_filter_limit_single_and_rows(store: Store, tmp_path: Path) -> None:
    seed_utilization(store)
    only_b = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of=KIT_AS_OF, weeks=4, kit_code="KIT-B"
    )
    assert [kit["kit_code"] for kit in only_b["kits"]] == ["KIT-B"]
    assert only_b["totals"]["kit_count"] == 1
    assert only_b["totals"]["utilization_percent"] == 17.86

    limited = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of=KIT_AS_OF, weeks=4, limit=1
    )
    assert [kit["kit_code"] for kit in limited["kits"]] == ["KIT-A"]
    assert limited["totals"]["kit_count"] == 3
    assert limited["totals"]["component_booked_seconds"] == 30 * DAY
    assert len(limited["fleet_weeks"]) == 4

    single = kit_utilization_trend.kit_utilization_trend(store, "KIT-B", as_of=KIT_AS_OF, weeks=4)
    assert single["rank"] == 2
    assert single["weeks_count"] == 4
    assert single["slope_percentage_points_per_week"] == 7.14

    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, weeks=4)
    rows = kit_utilization_trend.kit_utilization_trend_rows(report)
    assert len(rows) == 12
    assert rows[0] == {
        "kit_code": "KIT-A",
        "week_start": "2026-02-02T00:00:00Z",
        "week_end": "2026-02-09T00:00:00Z",
        "component_booked_seconds": 2 * DAY,
        "component_capacity_seconds": 14 * DAY,
        "utilization_percent": 14.29,
        "delta_percentage_points": None,
        "direction": None,
        "whole_kit_seconds": DAY,
        "whole_kit_percent": 14.29,
        "any_component_seconds": DAY,
        "partial_seconds": 0,
        "idle_seconds": 6 * DAY,
        "active_components": 2,
        "reservation_lines": 2,
        "whole_kit_reservations": 1,
        "partial_reservations": 0,
    }
    assert [row["kit_code"] for row in rows] == ["KIT-A"] * 4 + ["KIT-B"] * 4 + ["KIT-EMPTY"] * 4
    assert_trend_rows_refuse_foreign(
        kit_utilization_trend.kit_utilization_trend_rows, "kits", "kit_code", "KIT-A"
    )


def _kit_utilization_single_week_retired_and_offset_equivalence(
    store: Store, tmp_path: Path
) -> None:
    seed_utilization(store)
    one = kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, weeks=1)
    assert one["window_start"] == "2026-02-23T00:00:00Z"
    kit_a = one["kits"][0]
    assert kit_a["kit_code"] == "KIT-A"
    assert kit_a["utilization_percent"] == 57.14
    assert kit_a["slope_percentage_points_per_week"] is None
    assert kit_a["change_percentage_points"] is None
    assert kit_a["trend"] == "insufficient_data"

    set_asset_status(store, "GEN-2", "retired")
    kit_b = kit_utilization_trend.kit_utilization_trend(store, "KIT-B", as_of=KIT_AS_OF, weeks=4)
    assert kit_b["has_unrentable_component"] is True
    assert "unrentable_component" in kit_b["reasons"]
    assert kit_b["component_booked_seconds"] == 10 * DAY

    offset = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of="2026-03-04T02:00:00+02:00", weeks=4
    )
    plain = kit_utilization_trend.kit_utilization_trend_report(
        store, as_of="2026-03-04T00:00:00Z", weeks=4
    )
    assert offset["window_start"] == plain["window_start"] == "2026-02-02T00:00:00Z"
    assert offset["totals"] == plain["totals"]


def _kit_utilization_empty_store_and_read_only(store: Store, tmp_path: Path) -> None:
    report = kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, weeks=4)
    assert report["kits"] == []
    assert report["totals"]["kit_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"]["slope_percentage_points_per_week"] is None
    assert all(week["utilization_percent"] is None for week in report["fleet_weeks"])

    seed_utilization(store)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, weeks=4)
    kit_utilization_trend.kit_utilization_trend(store, "KIT-A", as_of=KIT_AS_OF, weeks=4)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before == after


def _kit_utilization_validation_matrix(store: Store, tmp_path: Path) -> None:
    seed_fleet(store, kits=True)
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of=datetime(2026, 3, 4))
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(
            store, as_of=datetime(2026, 3, 4, tzinfo=OffsetlessTz())
        )
    with raises_code(ValidationError, "bad_time"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of="2026-03-04T00:00:00.500Z")
    for bad_weeks in (0, 53, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_utilization_trend.kit_utilization_trend_report(
                store, as_of=KIT_AS_OF, weeks=bad_weeks
            )
    for bad_limit in (0, 1001, True, 10**5000):
        with raises_code(ValidationError, "bad_int"):
            kit_utilization_trend.kit_utilization_trend_report(
                store, as_of=KIT_AS_OF, limit=bad_limit
            )
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization_trend.kit_utilization_trend_report(store, as_of=KIT_AS_OF, kit_code="KIT-Z")
    with raises_code(NotFoundError, "kit_not_found"):
        kit_utilization_trend.kit_utilization_trend(store, "KIT-Z", as_of=KIT_AS_OF)
    with raises_code(ValidationError, "bad_code"):
        kit_utilization_trend.kit_utilization_trend(store, "not a kit!", as_of=KIT_AS_OF)


KIT_METRIC = (
    "utilization",
    seed_utilization,
    (
        (False, _kit_utilization_exact_weekly_trend_and_slopes),
        (False, _kit_utilization_declining_idle_streak_and_clipping),
        (False, _kit_utilization_filter_limit_single_and_rows),
        (False, _kit_utilization_single_week_retired_and_offset_equivalence),
        (False, _kit_utilization_empty_store_and_read_only),
        (False, _kit_utilization_validation_matrix),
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

# --- utilization ---------------------------------------------------------
# Category and depot utilisation trend: exact asset-seconds, points, splits.
#
# One parametrized suite per scope; the seeded world and every expected
# number are the ones the two single-scope suites asserted.

UTILIZATION_DAY = 86_400

UTILIZATION_START = "2026-01-01T00:00:00Z"

UTILIZATION_END = "2026-04-01T00:00:00Z"

UTILIZATION_SCOPES = trend_scopes(
    (
        category_utilization_trend_report,
        category_utilization_trend,
        category_utilization_trend_rows,
    ),
    (depot_utilization_trend_report, depot_utilization_trend, depot_utilization_trend_rows),
)


def _utilization_entry(report: dict, code: str, scope: dict[str, Any]) -> dict:
    return next(row for row in report[scope["entries"]] if row[scope["code"]] == code)


def _utilization_seed(store: Store, scope: dict[str, Any]) -> None:
    seed_scoped_utilization_world(store, scope["name"], UTILIZATION_START, UTILIZATION_END)


def _check_utilization_scoped_trend_is_exact(store: Store, scope: dict[str, Any]) -> None:
    _utilization_seed(store, scope)
    before = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    report = scope["report"](store, UTILIZATION_START, UTILIZATION_END)
    after = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert before is not None and after is not None and before["n"] == after["n"]
    assert [row[scope["code"]] for row in report[scope["entries"]]] == scoped(
        scope, ["TOOL", "POWER", "EMPTY"], ["SOUTH", "NORTH", "EAST", "WEST"]
    )
    assert report[scope["count"]] == scoped(scope, 3, 4)
    assert report["truncated"] is False
    first = _utilization_entry(report, scoped(scope, "POWER", "NORTH"), scope)
    assert first["rank"] == 2
    assert first["asset_count"] == 3
    if scope["name"] == "category":
        assert first["depot_count"] == 1
    assert [m["month"] for m in first["months"]] == ["2026-01", "2026-02", "2026-03"]
    assert all(m["complete"] for m in first["months"])
    assert [m["exposure_seconds"] for m in first["months"]] == [
        62 * UTILIZATION_DAY,
        70 * UTILIZATION_DAY,
        93 * UTILIZATION_DAY,
    ]
    assert_month_fields(
        first["months"],
        booked_seconds=[int(15.5 * UTILIZATION_DAY), 28 * UTILIZATION_DAY, 31 * UTILIZATION_DAY],
    )
    assert [m["maintenance_seconds"] for m in first["months"]] == [31 * UTILIZATION_DAY, 0, 0]
    assert [m["transfer_seconds"] for m in first["months"]] == [0, 7 * UTILIZATION_DAY, 0]
    assert [m["idle_seconds"] for m in first["months"]] == [
        int(15.5 * UTILIZATION_DAY),
        35 * UTILIZATION_DAY,
        62 * UTILIZATION_DAY,
    ]
    assert [m["utilization_percent"] for m in first["months"]] == [25.0, 40.0, 33.33]
    assert [m["delta_percentage_points"] for m in first["months"]] == [None, 15.0, -6.67]
    assert [m["share_of_fleet_booked_percent"] for m in first["months"]] == [33.33, 50.0, 66.67]
    assert [m["asset_count"] for m in first["months"]] == [2, 3, 3]
    assert [m["active_assets"] for m in first["months"]] == [1, 2, 1]
    assert [m["idle_assets"] for m in first["months"]] == [1, 1, 2]
    assert [m["reservation_lines"] for m in first["months"]] == [2, 2, 1]
    assert first["exposure_seconds"] == 225 * UTILIZATION_DAY
    assert first["booked_seconds"] == int(74.5 * UTILIZATION_DAY)
    assert first["idle_seconds"] == int(112.5 * UTILIZATION_DAY)
    assert first["utilization_percent"] == 33.11
    assert first["band"] == "moderate"
    assert first["first_month_percent"] == 25.0
    assert first["last_month_percent"] == 33.33
    assert first["change_percentage_points"] == 8.33
    assert first["slope_percentage_points_per_month"] == 4.17
    assert first["momentum_percentage_points"] == 11.2
    assert first["direction"] == "improving"
    assert first["peak_month"] == "2026-02"
    assert first["trough_month"] == "2026-01"
    assert first["active_months"] == 3
    assert first["idle_months"] == 0
    assert first["reasons"] == []
    second = _utilization_entry(report, scoped(scope, "TOOL", "SOUTH"), scope)
    assert second["rank"] == 1
    if scope["name"] == "category":
        assert second["asset_count"] == 2
        assert second["depot_count"] == 1
    assert [m["exposure_seconds"] for m in second["months"]] == [
        62 * UTILIZATION_DAY,
        56 * UTILIZATION_DAY,
        62 * UTILIZATION_DAY,
    ]
    assert [m["booked_seconds"] for m in second["months"]] == [
        31 * UTILIZATION_DAY,
        28 * UTILIZATION_DAY,
        int(15.5 * UTILIZATION_DAY),
    ]
    assert [m["idle_seconds"] for m in second["months"]] == [
        31 * UTILIZATION_DAY,
        28 * UTILIZATION_DAY,
        int(46.5 * UTILIZATION_DAY),
    ]
    assert [m["utilization_percent"] for m in second["months"]] == [50.0, 50.0, 25.0]
    assert [m["delta_percentage_points"] for m in second["months"]] == [None, 0.0, -25.0]
    assert [m["share_of_fleet_booked_percent"] for m in second["months"]] == [66.67, 50.0, 33.33]
    assert [m["reservation_lines"] for m in second["months"]] == [1, 1, 1]
    assert second["exposure_seconds"] == 180 * UTILIZATION_DAY
    assert second["booked_seconds"] == int(74.5 * UTILIZATION_DAY)
    assert second["utilization_percent"] == 41.39
    assert second["band"] == "moderate"
    assert second["change_percentage_points"] == -25.0
    assert second["slope_percentage_points_per_month"] == -12.5
    assert second["momentum_percentage_points"] == -13.14
    assert second["direction"] == "declining"
    assert second["peak_month"] == "2026-01"
    assert second["trough_month"] == "2026-03"
    assert second["reasons"] == ["declining"]
    if scope["name"] == "category":
        empty = _utilization_entry(report, "EMPTY", scope)
        assert empty["rank"] == 3
        assert empty["asset_count"] == 0
        assert empty["depot_count"] == 0
        assert empty["exposure_seconds"] == 0
        assert empty["utilization_percent"] is None
        assert empty["band"] == "unrated"
        assert empty["direction"] == "insufficient_data"
        assert empty["peak_month"] is None
        assert [m["utilization_percent"] for m in empty["months"]] == [None, None, None]
        assert [m["share_of_fleet_booked_percent"] for m in empty["months"]] == [0.0, 0.0, 0.0]
        assert empty["reasons"] == ["no_rentable_assets"]
    else:
        east = _utilization_entry(report, "EAST", scope)
        assert east["rank"] == 3
        assert east["asset_count"] == 0
        assert east["exposure_seconds"] == 0
        assert east["utilization_percent"] is None
        assert east["band"] == "unrated"
        assert east["direction"] == "insufficient_data"
        assert east["peak_month"] is None
        assert [m["utilization_percent"] for m in east["months"]] == [None, None, None]
        assert [m["share_of_fleet_booked_percent"] for m in east["months"]] == [0.0, 0.0, 0.0]
        assert east["reasons"] == ["no_rentable_assets"]
        west = _utilization_entry(report, "WEST", scope)
        assert west["rank"] == 4
        assert west["active"] is False
        assert west["reasons"] == ["inactive_depot", "no_rentable_assets"]

    for entry in report[scope["entries"]]:
        for month in entry["months"]:
            assert (
                month["booked_seconds"]
                + month["maintenance_seconds"]
                + month["transfer_seconds"]
                + month["idle_seconds"]
                == month["exposure_seconds"]
            )

    fleet = report["fleet_months"]
    assert [m["exposure_seconds"] for m in fleet] == [
        124 * UTILIZATION_DAY,
        126 * UTILIZATION_DAY,
        155 * UTILIZATION_DAY,
    ]
    assert [m["booked_seconds"] for m in fleet] == [
        int(46.5 * UTILIZATION_DAY),
        56 * UTILIZATION_DAY,
        int(46.5 * UTILIZATION_DAY),
    ]
    assert [m["maintenance_seconds"] for m in fleet] == [31 * UTILIZATION_DAY, 0, 0]
    assert [m["transfer_seconds"] for m in fleet] == [0, 7 * UTILIZATION_DAY, 0]
    assert [m["idle_seconds"] for m in fleet] == [
        int(46.5 * UTILIZATION_DAY),
        63 * UTILIZATION_DAY,
        int(108.5 * UTILIZATION_DAY),
    ]
    assert [m["utilization_percent"] for m in fleet] == [37.5, 44.44, 30.0]
    assert [m["delta_percentage_points"] for m in fleet] == [None, 6.94, -14.44]
    assert [m["share_of_fleet_booked_percent"] for m in fleet] == [100.0, 100.0, 100.0]
    assert [m["asset_count"] for m in fleet] == [4, 5, 5]
    assert [m["active_assets"] for m in fleet] == [2, 3, 2]
    assert [m["idle_assets"] for m in fleet] == [2, 2, 3]
    assert [m["reservation_lines"] for m in fleet] == [3, 3, 2]
    for index, month in enumerate(fleet):
        assert month["booked_seconds"] == sum(
            entry["months"][index]["booked_seconds"] for entry in report[scope["entries"]]
        )
        assert month["exposure_seconds"] == sum(
            entry["months"][index]["exposure_seconds"] for entry in report[scope["entries"]]
        )

    totals = report["totals"]
    assert totals[scope["count"]] == scoped(scope, 3, 4)
    assert totals["asset_count"] == 5
    assert totals["excluded_retired_or_lost"] == 1
    assert totals["excluded_not_in_service"] == 1
    assert totals["month_count"] == 3
    assert totals["exposure_seconds"] == 405 * UTILIZATION_DAY
    assert totals["booked_seconds"] == 149 * UTILIZATION_DAY
    assert totals["maintenance_seconds"] == 31 * UTILIZATION_DAY
    assert totals["transfer_seconds"] == 7 * UTILIZATION_DAY
    assert totals["idle_seconds"] == 218 * UTILIZATION_DAY
    assert totals["utilization_percent"] == 36.79
    if scope["name"] == "category":
        assert_counts(
            totals, "band_counts", high=0, healthy=0, moderate=2, low=0, idle=0, unrated=1
        )
        assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=1)
        assert totals["best_category"] == "TOOL"
        assert totals["worst_category"] == "POWER"
    else:
        assert_counts(
            totals, "band_counts", high=0, healthy=0, moderate=2, low=0, idle=0, unrated=2
        )
        assert_direction_counts(totals, improving=1, stable=0, declining=1, insufficient_data=2)
        assert totals["best_depot"] == "SOUTH"
        assert totals["worst_depot"] == "NORTH"


def _check_utilization_partial_months_filters_limit_and_single(
    store: Store, scope: dict[str, Any]
) -> None:
    _utilization_seed(store, scope)
    partial = scope["report"](store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z")
    first = _utilization_entry(partial, scoped(scope, "POWER", "NORTH"), scope)
    assert [m["complete"] for m in first["months"]] == [False, False]
    assert [m["exposure_seconds"] for m in first["months"]] == [
        34 * UTILIZATION_DAY,
        28 * UTILIZATION_DAY,
    ]
    assert [m["booked_seconds"] for m in first["months"]] == [
        int(1.5 * UTILIZATION_DAY),
        14 * UTILIZATION_DAY,
    ]
    assert [m["utilization_percent"] for m in first["months"]] == [4.41, 50.0]
    assert [m["asset_count"] for m in first["months"]] == [2, 2]
    assert first["change_percentage_points"] == 45.59
    second = _utilization_entry(partial, scoped(scope, "TOOL", "SOUTH"), scope)
    assert [m["utilization_percent"] for m in second["months"]] == [50.0, 50.0]
    assert second["direction"] == "stable"
    assert second["slope_percentage_points_per_month"] == 0.0
    if scope["name"] == "category":
        filtered = scope["report"](store, UTILIZATION_START, UTILIZATION_END, category_code="TOOL")
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["TOOL"]
    else:
        filtered = scope["report"](store, UTILIZATION_START, UTILIZATION_END, depot_code="SOUTH")
        assert [row[scope["code"]] for row in filtered[scope["entries"]]] == ["SOUTH"]
    assert filtered[scope["entries"]][0]["rank"] == 1
    assert filtered["totals"]["booked_seconds"] == 149 * UTILIZATION_DAY
    if scope["name"] == "category":
        assert filtered["totals"][scope["count"]] == 3

        north = scope["report"](store, UTILIZATION_START, UTILIZATION_END, depot_code="NORTH")
        assert [row[scope["code"]] for row in north[scope["entries"]]] == ["POWER", "EMPTY", "TOOL"]
        assert _utilization_entry(north, "POWER", scope)["booked_seconds"] == int(
            74.5 * UTILIZATION_DAY
        )
        assert _utilization_entry(north, "TOOL", scope)["asset_count"] == 0
        assert _utilization_entry(north, "TOOL", scope)["utilization_percent"] is None
        assert north["totals"]["asset_count"] == 3
        assert north["totals"]["exposure_seconds"] == 225 * UTILIZATION_DAY
        assert north["totals"]["utilization_percent"] == 33.11
        assert north["totals"]["best_category"] == "POWER"
        assert north["totals"]["worst_category"] == "POWER"
    else:
        assert filtered["totals"][scope["count"]] == 4

        power = scope["report"](store, UTILIZATION_START, UTILIZATION_END, category_code="POWER")
        assert entry_codes(power, scope["entries"], scope["code"]) == [
            "NORTH",
            "EAST",
            "SOUTH",
            "WEST",
        ]
        assert _utilization_entry(power, "NORTH", scope)["booked_seconds"] == int(
            74.5 * UTILIZATION_DAY
        )
        assert _utilization_entry(power, "SOUTH", scope)["asset_count"] == 0
        assert _utilization_entry(power, "SOUTH", scope)["utilization_percent"] is None
        assert power["totals"]["asset_count"] == 3
        assert power["totals"]["exposure_seconds"] == 225 * UTILIZATION_DAY
        assert power["totals"]["utilization_percent"] == 33.11
        assert power["totals"]["best_depot"] == "NORTH"
        assert power["totals"]["worst_depot"] == "NORTH"

    limited = scope["report"](store, UTILIZATION_START, UTILIZATION_END, limit=1)
    assert [row[scope["code"]] for row in limited[scope["entries"]]] == scoped(
        scope, ["TOOL"], ["SOUTH"]
    )
    assert limited[scope["count"]] == 1
    assert limited["truncated"] is True
    assert limited["totals"]["booked_seconds"] == 149 * UTILIZATION_DAY
    assert len(limited["fleet_months"]) == 3
    if scope["name"] == "category":
        single = scope["trend"](store, "POWER", UTILIZATION_START, UTILIZATION_END)
        assert single["category"]["rank"] == 2
        assert single["category"]["utilization_percent"] == 33.11
    else:
        single = scope["trend"](store, "NORTH", UTILIZATION_START, UTILIZATION_END)
        assert single["depot"]["rank"] == 2
        assert single["depot"]["utilization_percent"] == 33.11
    assert single["totals"]["booked_seconds"] == 149 * UTILIZATION_DAY
    if scope["name"] == "category":
        empty = scope["trend"](store, "EMPTY", UTILIZATION_START, UTILIZATION_END)
        assert empty["category"]["rank"] == 3
        assert empty["category"]["band"] == "unrated"
    else:
        empty = scope["trend"](store, "EAST", UTILIZATION_START, UTILIZATION_END)
        assert empty["depot"]["rank"] == 3
        assert empty["depot"]["band"] == "unrated"

    rows = scope["rows"](scope["report"](store, UTILIZATION_START, UTILIZATION_END))
    assert len(rows) == scoped(scope, 9, 12)
    assert rows[0][scope["code"]] == scoped(scope, "TOOL", "SOUTH")
    assert rows[0]["rank"] == 1
    assert rows[0]["month"] == "2026-01"
    assert sum(row["booked_seconds"] for row in rows) == 149 * UTILIZATION_DAY
    assert sum(row["exposure_seconds"] for row in rows) == 405 * UTILIZATION_DAY
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: "nope"})
    code = "POWER" if scope["name"] == "category" else "NORTH"
    with raises_code(ValidationError, "bad_report"):
        scope["rows"]({scope["entries"]: [{scope["code"]: code}]})


def _check_utilization_offset_equivalence_and_empty_store(
    store: Store, scope: dict[str, Any]
) -> None:
    _utilization_seed(store, scope)
    offset = scope["report"](store, "2026-01-01T02:00:00+02:00", "2026-04-01T02:00:00+02:00")
    assert offset["starts_at"] == UTILIZATION_START
    assert offset["ends_at"] == UTILIZATION_END
    assert offset["totals"]["booked_seconds"] == 149 * UTILIZATION_DAY


def _check_utilization_empty_store(store: Store, scope: dict[str, Any]) -> None:
    report = scope["report"](store, UTILIZATION_START, UTILIZATION_END)
    assert report[scope["entries"]] == []
    assert report[scope["count"]] == 0
    assert report["totals"][scope["count"]] == 0
    assert report["totals"]["asset_count"] == 0
    assert report["totals"]["utilization_percent"] is None
    assert report["totals"][f"best_{scope['name']}"] is None
    assert report["totals"][f"worst_{scope['name']}"] is None
    assert [m["utilization_percent"] for m in report["fleet_months"]] == [None, None, None]
    assert_month_fields(report["fleet_months"], share_of_fleet_booked_percent=[None, None, None])


def _check_utilization_validation(store: Store, scope: dict[str, Any]) -> None:
    _utilization_seed(store, scope)
    assert_trend_validation(scope["report"], store, UTILIZATION_START, UTILIZATION_END)
    assert_trend_unknown(
        store,
        UTILIZATION_START,
        UTILIZATION_END,
        "NOWHERE",
        single=scope["trend"],
        entity=scope["singular"],
        report=scope["report"],
        filters=(scope["name"], scope["other"]),
    )


SCOPED_METRIC = _Metric(
    "utilization",
    UTILIZATION_SCOPES,
    None,
    None,
    (
        _Check("scoped_trend_is_exact", _check_utilization_scoped_trend_is_exact),
        _Check(
            "partial_months_filters_limit_and_single",
            _check_utilization_partial_months_filters_limit_and_single,
        ),
        _Check(
            "offset_equivalence_and_empty_store",
            _check_utilization_offset_equivalence_and_empty_store,
        ),
        _Check("empty_store", _check_utilization_empty_store),
        _Check("validation", _check_utilization_validation),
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


# Special (utilization2): the parts-sum-to-exposure invariant loops over
# every entry and month, so it is not a fixed expectation row.
def test_utilization2_month_parts_sum_to_exposure(store: Store) -> None:
    _seed_utilization2(store)
    report = monthly_utilization_trend_report(store, TREND_START_TEXT, TREND_APR_END_TEXT)
    for entry in report["assets"]:
        for month in entry["months"]:
            assert (
                month["booked_seconds"]
                + month["maintenance_seconds"]
                + month["transfer_seconds"]
                + month["idle_seconds"]
                == month["exposure_seconds"]
            )
