"""Shared machinery for the per-metric trend table tests.

The four scope tables (asset, customer, kit, scoped) were split into one
test file per metric; the imports, case types, step machinery and table
runners they shared live here once.  Every expected number stayed in the
metric files, moved verbatim.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import (
    datetime,
    timedelta,
    timezone,
)
from inspect import signature
from pathlib import Path
from typing import Any

import pytest

from conftest import (
    CREATED,
    TREND_APR_END_TEXT,
    TREND_JUL_END,
    TREND_JUL_END_TEXT,
    TREND_MAY_END,
    TREND_START,
    TREND_START_TEXT,
    OffsetlessTz,
    assert_count_values,
    assert_counts,
    assert_customer_rate_filter_limit_single_rows,
    assert_customer_rate_partial,
    assert_direction_counts,
    assert_empty_trend,
    assert_entry_month_sums,
    assert_fields,
    assert_month_fields,
    assert_offset_same_totals,
    assert_partial_offset_totals,
    assert_payment_totals_reconcile,
    assert_profit_partial_offset,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_trend_validation,
    assert_trend_validation_seeded,
    assert_unknown_trend_filters,
    audit_count,
    by_code,
    cli_ok,
    empty_trend_report,
    entry_codes,
    hire_span,
    insert_asset,
    insert_categories,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_depots,
    insert_maintenance,
    insert_maintenance_order,
    insert_payment,
    insert_reservation,
    insert_returned_rental,
    insert_still_out_hire,
    insert_transfer,
    maintenance_span,
    month_field,
    offset_trend_report,
    partial_trend_report,
    raises_code,
    read_only,
    seed_asset_trend_registry,
    seed_customer_money_world,
    seed_customer_rate_registry,
    seed_discount_registry,
    seed_fleet,
    seed_monthly_damage_hires,
    seed_trend_registry,
    set_asset_status,
    stamp,
)
from conftest import explicit_kit_reservation_row as _reservation
from kitward.errors import (
    NotFoundError,
    ValidationError,
)
from kitward.store import Store
from kitward.trend.metrics import profit as customer_profit_trend
from kitward.trend.metrics import profit as kit_profit_trend
from kitward.trend.metrics import revenue as customer_revenue_trend
from kitward.trend.metrics import revenue as kit_revenue_trend
from kitward.trend.metrics import utilization as kit_utilization_trend
from kitward.trend.metrics.damage import (
    asset_damage_trend,
    asset_damage_trend_report,
    asset_damage_trend_rows,
    category_damage_trend,
    category_damage_trend_report,
    category_damage_trend_rows,
    customer_damage_trend,
    customer_damage_trend_report,
    customer_damage_trend_rows,
    depot_damage_trend,
    depot_damage_trend_report,
    depot_damage_trend_rows,
    kit_damage_trend,
    kit_damage_trend_report,
    kit_damage_trend_rows,
)
from kitward.trend.metrics.profit import (
    asset_profit_trend,
    asset_profit_trend_report,
    asset_profit_trend_rows,
    category_profit_trend,
    category_profit_trend_report,
    category_profit_trend_rows,
    depot_profit_trend,
    depot_profit_trend_report,
    depot_profit_trend_rows,
)
from kitward.trend.metrics.revenue import (
    asset_revenue_trend,
    asset_revenue_trend_report,
    asset_revenue_trend_rows,
    category_revenue_trend,
    category_revenue_trend_report,
    category_revenue_trend_rows,
    depot_revenue_trend,
    depot_revenue_trend_report,
    depot_revenue_trend_rows,
)
from kitward.trend.metrics.utilization import (
    asset_monthly_utilization,
    category_utilization_trend,
    category_utilization_trend_report,
    category_utilization_trend_rows,
    depot_utilization_trend,
    depot_utilization_trend_report,
    depot_utilization_trend_rows,
    monthly_utilization_trend_report,
    monthly_utilization_trend_rows,
    utilization_trend,
    utilization_trend_rows,
)
from scoped_trend_seeders import (
    assert_worsening_rate_entry,
    seed_invariant_registry,
    seed_scoped_damage_world,
    seed_scoped_utilization_world,
)
from trend_seeders import (
    assert_scoped_rate_filter_limit_single_rows,
    assert_trend_limited,
    assert_trend_offset_exact,
    assert_trend_single,
    assert_trend_unknown,
    book_asset_span,
    scoped,
    trend_scopes,
)
from trend_seeders import customer_trend_rental as _revenue_rental
from trend_seeders import kit_trend_hire as _kit_hire

__all__ = [
    "ASSET_END",
    "ASSET_START",
    "AS_OF",
    "CREATED",
    "DAY",
    "GEN_DAMAGED",
    "JUL_END",
    "JUL_START",
    "MAY_END",
    "MAY_START",
    "REPORT",
    "ROWS",
    "SAW_DAMAGED",
    "SEED",
    "SINGLE",
    "STORE",
    "TREND_APR_END_TEXT",
    "TREND_JUL_END",
    "TREND_JUL_END_TEXT",
    "TREND_MAY_END",
    "TREND_START",
    "TREND_START_TEXT",
    "UTC",
    "WEEK",
    "WORLD",
    "AllIs",
    "AllTrue",
    "Any",
    "At",
    "Bind",
    "BindHelper",
    "Call",
    "CallEq",
    "Callable",
    "Case",
    "DirectionCounts",
    "EmptyReport",
    "Eq",
    "F",
    "FetchOne",
    "ForeignRows",
    "Helper",
    "In",
    "Is",
    "IsNot",
    "Len",
    "M",
    "Metric",
    "NotFoundError",
    "OffsetlessTz",
    "Order",
    "Path",
    "Raises",
    "Report",
    "RowsFields",
    "RowsSum",
    "SetOrder",
    "Single",
    "SingleCheck",
    "Store",
    "SumEq",
    "SumPathsEq",
    "ValidationError",
    "_Check",
    "_Metric",
    "_TrendCase",
    "_call",
    "_case_id",
    "_kit_hire",
    "_metric_cases",
    "_month",
    "_path",
    "_reservation",
    "_revenue_rental",
    "assert_count_values",
    "assert_counts",
    "assert_customer_rate_filter_limit_single_rows",
    "assert_customer_rate_partial",
    "assert_direction_counts",
    "assert_empty_trend",
    "assert_fields",
    "assert_month_fields",
    "assert_offset_same_totals",
    "assert_partial_offset_totals",
    "assert_profit_partial_offset",
    "assert_rows_sum",
    "assert_scoped_rate_filter_limit_single_rows",
    "assert_trend_limited",
    "assert_trend_offset_exact",
    "assert_trend_rows_refuse_foreign",
    "assert_trend_single",
    "assert_trend_unknown",
    "assert_trend_validation",
    "assert_trend_validation_seeded",
    "assert_unknown_trend_filters",
    "assert_worsening_rate_entry",
    "asset_cases",
    "asset_damage_trend",
    "asset_damage_trend_report",
    "asset_damage_trend_rows",
    "asset_monthly_utilization",
    "asset_profit_trend",
    "asset_profit_trend_report",
    "asset_profit_trend_rows",
    "asset_revenue_trend",
    "asset_revenue_trend_report",
    "asset_revenue_trend_rows",
    "audit_count",
    "book_asset_span",
    "by_code",
    "category_damage_trend",
    "category_damage_trend_report",
    "category_damage_trend_rows",
    "category_profit_trend",
    "category_profit_trend_report",
    "category_profit_trend_rows",
    "category_revenue_trend",
    "category_revenue_trend_report",
    "category_revenue_trend_rows",
    "category_utilization_trend",
    "category_utilization_trend_report",
    "category_utilization_trend_rows",
    "cli_ok",
    "customer_damage_trend",
    "customer_damage_trend_report",
    "customer_damage_trend_rows",
    "customer_profit_trend",
    "customer_revenue_trend",
    "datetime",
    "depot_damage_trend",
    "depot_damage_trend_report",
    "depot_damage_trend_rows",
    "depot_profit_trend",
    "depot_profit_trend_report",
    "depot_profit_trend_rows",
    "depot_revenue_trend",
    "depot_revenue_trend_report",
    "depot_revenue_trend_rows",
    "depot_utilization_trend",
    "depot_utilization_trend_report",
    "depot_utilization_trend_rows",
    "entry_codes",
    "hire_span",
    "insert_asset",
    "insert_categories",
    "insert_category",
    "insert_charge",
    "insert_customer",
    "insert_depot",
    "insert_depots",
    "insert_maintenance",
    "insert_maintenance_order",
    "insert_payment",
    "insert_reservation",
    "insert_returned_rental",
    "insert_still_out_hire",
    "insert_transfer",
    "kit_cases",
    "kit_damage_trend",
    "kit_damage_trend_report",
    "kit_damage_trend_rows",
    "kit_profit_trend",
    "kit_revenue_trend",
    "kit_utilization_trend",
    "maintenance_span",
    "month_field",
    "monthly_utilization_trend_report",
    "monthly_utilization_trend_rows",
    "offset_trend_report",
    "partial_trend_report",
    "pytest",
    "raises_code",
    "read_only",
    "run_asset_case",
    "run_customer_case",
    "run_kit_case",
    "run_scoped_case",
    "scoped",
    "scoped_cases",
    "seed_asset_trend_registry",
    "seed_customer_money_world",
    "seed_customer_rate_registry",
    "seed_discount_registry",
    "seed_fleet",
    "seed_invariant_registry",
    "seed_monthly_damage_hires",
    "seed_scoped_damage_world",
    "seed_scoped_utilization_world",
    "seed_trend_registry",
    "set_asset_status",
    "stamp",
    "timedelta",
    "timezone",
    "trend_scopes",
    "utilization_trend",
    "utilization_trend_rows",
]


DAY = 86400
GEN_DAMAGED = (0, 0, 1, 1, 2, 2)
SAW_DAMAGED = (2, 2, 1, 1, 0, 0)
UTC = timezone.utc
AS_OF = datetime(2026, 3, 4, 12, 0, tzinfo=UTC)
WEEK = 604_800


@dataclass(frozen=True)
class _TrendCase:
    """One table row: metric, scenario, shared seed, check, window."""

    metric: str
    scenario: str
    seed: Callable[[Store, tuple[Any, Any]], Store] | None
    check: Callable[[Store, Path, tuple[Any, Any], tuple[Any, ...]], None]
    window: tuple[Any, Any]
    params: tuple[Any, ...] = ()


def _metric_cases(
    metric: str,
    seed: Callable[[Store, tuple[Any, Any]], Store],
    window: tuple[Any, Any],
    rows: list[tuple[Any, ...]],
) -> list[_TrendCase]:
    """Expand one metric's rows: (scenario, check[, seed[, params]]).

    The seed defaults to the metric's shared seed; a row naming None
    runs on an unseeded store (empty-store and validation scenarios).
    """
    cases = []
    for row in rows:
        scenario, check = row[0], row[1]
        row_seed = row[2] if len(row) > 2 else seed
        params = row[3] if len(row) > 3 else ()
        cases.append(_TrendCase(metric, scenario, row_seed, check, window, params))
    return cases


def _case_id(case: _TrendCase) -> str:
    suffix = ""
    if case.params:
        shown = (
            case.params if all(isinstance(p, (int, str)) for p in case.params) else case.params[-1:]
        )
        suffix = "-" + "-".join(str(p) for p in shown)
    return f"{case.metric}-{case.scenario}{suffix}"


# Shared windows: the May metrics and the July-text metrics each used
# one identical window in their old files.
MAY_START = TREND_START
MAY_END = TREND_MAY_END
JUL_START = TREND_START_TEXT
JUL_END = TREND_JUL_END_TEXT


def _month(month: int, day: int = 15) -> datetime:
    """Shared by the profit and revenue seeds (identical in both)."""
    return datetime(2026, month, day, 9, tzinfo=UTC)


@dataclass(frozen=True)
class _Check:
    """One check of a metric: its cases are (scope, *extra arguments)."""

    name: str
    run: Callable[..., None]
    cases: tuple[tuple[Any, ...], ...] = (("category",), ("depot",))
    extra_names: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Metric:
    name: str
    scopes: dict[str, dict[str, Any]]
    extras: dict[str, dict[str, Any]] | None
    seed_world: Callable[[Store, dict[str, Any], str], Store] | None
    checks: tuple[_Check, ...]


@dataclass(frozen=True)
class Case:
    name: str
    seeded: bool
    steps: tuple[tuple[Any, ...], ...]


@dataclass(frozen=True)
class Metric:
    name: str
    seed: Callable[[Store], Any]
    report: Callable[..., Any]
    single: Callable[..., Any] | None
    rows: Callable[..., Any]
    start: Any
    end: Any
    cases: tuple[Case, ...]


@dataclass(frozen=True)
class Var:
    name: str


@dataclass(frozen=True)
class _PathRef:
    path: str


def _path(path: str) -> _PathRef:
    return _PathRef(path)


@dataclass(frozen=True)
class _CallRef:
    func: Any
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


def _call(func: Any, *args: Any, **kwargs: Any) -> _CallRef:
    """A metric call in step data, made only when the step runs."""
    return _CallRef(func, args, kwargs)


@dataclass(frozen=True)
class _GetItemRef:
    value: Any
    key: Any


# Step constructors: each returns the step tuple the runner executes.
def Report(var, window=None, read_only=False, **kwargs):
    return ("report", var, kwargs, window, read_only)


def EmptyReport(var, **kwargs):
    return ("empty_report", var, kwargs)


def FetchOne(var, sql):
    return ("fetch_one", var, sql)


def At(path):
    return ("at", path)


def F(**fields):
    return ("fields", None, fields)


def M(**fields):
    return ("months", None, fields)


def Order(path, field, expected):
    return ("order", path, field, expected)


def SetOrder(path, field, expected):
    return ("set_order", path, field, expected)


def Eq(path, expected):
    return ("eq", path, expected)


def Len(path, expected):
    return ("len", path, expected)


def Is(path, expected):
    return ("is", path, expected)


def IsNot(path, expected):
    return ("is_not", path, expected)


def In(value, path):
    return ("in", value, path)


def AllTrue(path, field):
    return ("all_true", path, field)


def AllIs(path, field, expected):
    return ("all_is", path, field, expected)


def SumEq(path, field, expected):
    return ("sum_eq", path, field, expected)


def SumPathsEq(terms, expected):
    return ("sum_paths_eq", terms, expected)


def RowsFields(path, fields, expected):
    return ("rows_fields", path, fields, expected)


def Call(func, args=(), **kwargs):
    return ("call", None, func, args, kwargs)


def Bind(var, func, args=(), **kwargs):
    return ("call", var, func, args, kwargs)


def CallEq(func, args, expected, **kwargs):
    return ("call_eq", func, args, kwargs, expected)


def Raises(error, code, func, args=(), **kwargs):
    return ("raises", error, code, func, args, kwargs)


def Helper(func, args=(), **kwargs):
    return ("helper", None, func, args, kwargs)


def BindHelper(var, func, args=(), **kwargs):
    return ("helper", var, func, args, kwargs)


def Single(code, var="single", **kwargs):
    return ("single", var, code, kwargs)


def SingleCheck(code, rank, var=None, **kwargs):
    return ("single_check", code, rank, var, kwargs)


def RowsSum(field, total):
    return ("rows_sum", field, total)


def ForeignRows():
    return ("foreign_rows",)


def DirectionCounts(path="report.totals", **counts):
    return ("direction_counts", path, counts)


class _Placeholder:
    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:
        return self.name


WORLD = _Placeholder("WORLD")
STORE = _Placeholder("STORE")
TMP_PATH = _Placeholder("TMP_PATH")
START = _Placeholder("START")
END = _Placeholder("END")
SEED = _Placeholder("SEED")
REPORT = _Placeholder("REPORT")
SINGLE = _Placeholder("SINGLE")
ROWS = _Placeholder("ROWS")

_CODE_KEYS = ("asset_code", "category_code", "depot_code", "code", "label", "month")


def _resolve_path(env: dict[str, Any], path: str) -> Any:
    segments = path.split(".")
    current = env[segments[0]]
    for segment in segments[1:]:
        if ":" in segment:
            lo, _, hi = segment.partition(":")
            current = current[slice(int(lo) if lo else None, int(hi) if hi else None)]
        elif isinstance(current, dict):
            current = current[segment]
        elif segment.lstrip("-").isdigit():
            current = current[int(segment)]
        else:
            current = next(
                row
                for row in current
                if any(row.get(key) == segment for key in _CODE_KEYS if key in row)
            )
    return current


def _resolve(env: dict[str, Any], value: Any) -> Any:
    if isinstance(value, _Placeholder):
        return env[value.name]
    if isinstance(value, Var):
        return env[value.name]
    if isinstance(value, _PathRef):
        return _resolve_path(env, value.path)
    if isinstance(value, _CallRef):
        func = _resolve(env, value.func)
        return func(*_resolve(env, value.args), **_resolve(env, value.kwargs))
    if isinstance(value, _GetItemRef):
        return _resolve(env, value.value)[_resolve(env, value.key)]
    if isinstance(value, list):
        return [_resolve(env, item) for item in value]
    if isinstance(value, tuple):
        return tuple(_resolve(env, item) for item in value)
    if isinstance(value, set):
        return {_resolve(env, item) for item in value}
    if isinstance(value, dict):
        return {key: _resolve(env, item) for key, item in value.items()}
    return value


def _run_step(env: dict[str, Any], metric: Metric, step: tuple[Any, ...]) -> None:
    kind = step[0]
    if kind == "report":
        _, var, kwargs, window, read_only_flag = step
        start, end = window if window else (metric.start, metric.end)
        start, end = _resolve(env, start), _resolve(env, end)
        if read_only_flag:
            with read_only(env["WORLD"]):
                env[var] = metric.report(env["WORLD"], start, end, **_resolve(env, kwargs))
        else:
            env[var] = metric.report(env["WORLD"], start, end, **_resolve(env, kwargs))
    elif kind == "empty_report":
        fresh = Store.open(env["TMP_PATH"] / "empty.db")
        try:
            env[step[1]] = metric.report(fresh, metric.start, metric.end, **_resolve(env, step[2]))
        finally:
            fresh.close()
    elif kind == "fetch_one":
        env[step[1]] = env["WORLD"].fetch_one(step[2])
    elif kind == "call":
        _, var, func, args, kwargs = step
        result = _resolve(env, func)(*_resolve(env, args), **_resolve(env, kwargs))
        if var is not None:
            env[var] = result
    elif kind == "call_eq":
        _, func, args, kwargs, expected = step
        assert _resolve(env, func)(*_resolve(env, args), **_resolve(env, kwargs)) == _resolve(
            env, expected
        )
    elif kind == "raises":
        _, error, code, func, args, kwargs = step
        if code is None:
            with pytest.raises(error):
                _resolve(env, func)(*_resolve(env, args), **_resolve(env, kwargs))
        else:
            with raises_code(error, code):
                _resolve(env, func)(*_resolve(env, args), **_resolve(env, kwargs))
    elif kind == "at":
        env["_at"] = step[1]
    elif kind == "helper":
        _, var, func, args, kwargs = step
        result = func(
            metric.report,
            env["WORLD"],
            metric.start,
            metric.end,
            *_resolve(env, args),
            **_resolve(env, kwargs),
        )
        if var is not None:
            env[var] = result
    elif kind == "single":
        _, var, code, kwargs = step
        env[var] = metric.single(env["WORLD"], code, metric.start, metric.end, **kwargs)
    elif kind == "single_check":
        _, code, rank, var, kwargs = step
        found = assert_trend_single(
            metric.single,
            env["WORLD"],
            code,
            metric.start,
            metric.end,
            "asset",
            "asset_code",
            rank,
            **_resolve(env, kwargs),
        )
        if var is not None:
            env[var] = found
    elif kind == "rows":
        env["rows"] = metric.rows(metric.report(env["WORLD"], metric.start, metric.end))
    elif kind == "entry_month_sums":
        _, path, field, each = step
        entries = {row["asset_code"]: row for row in _resolve_path(env, path)}
        assert_entry_month_sums(entries, field, _resolve(env, each))
    elif kind == "rows_sum":
        assert_rows_sum(env["rows"], step[1], _resolve(env, step[2]))
    elif kind == "foreign_rows":
        assert_trend_rows_refuse_foreign(metric.rows, "assets", "asset_code", "X")
    elif kind == "direction_counts":
        assert_direction_counts(_resolve_path(env, step[1]), **step[2])
    elif kind == "reconcile":
        assert_payment_totals_reconcile(
            _resolve_path(env, step[1]), "", "unattributed_", "out_of_scope_", **step[2]
        )
    elif kind == "empty_file":
        env[step[1]] = empty_trend_report(env["TMP_PATH"], metric.report, metric.start, metric.end)
    elif kind == "fields":
        _, path, expected = step
        path = path or env["_at"]
        target = _resolve_path(env, path)
        for field, value in expected.items():
            assert target[field] == _resolve(env, value), f"{path}.{field}"
    elif kind == "months":
        _, path, expected = step
        path = path or env["_at"]
        rows = _resolve_path(env, path)
        for field, values in expected.items():
            assert [row[field] for row in rows] == _resolve(env, values), f"{path}.{field}"
    elif kind == "order":
        _, path, field, expected = step
        rows = _resolve_path(env, path)
        assert [row[field] for row in rows] == _resolve(env, expected)
    elif kind == "set_order":
        _, path, field, expected = step
        rows = _resolve_path(env, path)
        assert {row[field] for row in rows} == _resolve(env, expected)
    elif kind == "eq":
        assert _resolve_path(env, step[1]) == _resolve(env, step[2])
    elif kind == "len":
        assert len(_resolve_path(env, step[1])) == _resolve(env, step[2])
    elif kind == "is":
        assert _resolve_path(env, step[1]) is _resolve(env, step[2])
    elif kind == "is_not":
        assert _resolve_path(env, step[1]) is not _resolve(env, step[2])
    elif kind == "in":
        assert _resolve(env, step[1]) in _resolve_path(env, step[2])
    elif kind == "not_in":
        assert _resolve(env, step[1]) not in _resolve_path(env, step[2])
    elif kind == "in_tuple":
        assert _resolve_path(env, step[1]) in _resolve(env, step[2])
    elif kind == "all_true":
        assert all(row[step[2]] for row in _resolve_path(env, step[1]))
    elif kind == "all_is":
        assert all(row[step[2]] is _resolve(env, step[3]) for row in _resolve_path(env, step[1]))
    elif kind == "sum_eq":
        _, path, field, expected = step
        assert sum(row[field] for row in _resolve_path(env, path)) == _resolve(env, expected)
    elif kind == "sum_paths_eq":
        _, terms, expected = step
        total = 0
        for term in terms:
            if term[0] == "sum":
                _, sign, path, field = term
                total += sign * sum(row[field] for row in _resolve_path(env, path))
            else:
                sign, path = term
                total += sign * _resolve_path(env, path)
        assert total == _resolve(env, expected)
    elif kind == "rows_fields":
        _, path, fields, expected = step
        rows = _resolve_path(env, path)
        assert [tuple(row[field] for field in fields) for row in rows] == _resolve(env, expected)
    else:
        raise AssertionError(f"unknown step {kind!r}")


ASSET_START = START
ASSET_END = END


def run_asset_case(metric: Metric, case: Case, store: Store, tmp_path: Path) -> None:
    if case.seeded:
        metric.seed(store)
    env: dict[str, Any] = {
        "WORLD": store,
        "STORE": store,
        "TMP_PATH": tmp_path,
        "START": metric.start,
        "END": metric.end,
        "SEED": metric.seed,
        "REPORT": metric.report,
        "SINGLE": metric.single,
        "ROWS": metric.rows,
    }
    for step in case.steps:
        _run_step(env, metric, step)


def asset_cases(metrics: tuple[Metric, ...]) -> list[tuple[Metric, Case]]:
    return [(metric, case) for metric in metrics for case in metric.cases]


def run_customer_case(case: _TrendCase, store: Store, tmp_path: Path) -> None:
    world = case.seed(store, case.window) if case.seed is not None else store
    case.check(world, tmp_path, case.window, case.params)


def kit_cases(entry: tuple[Any, ...]) -> tuple[tuple[Any, ...], ...]:
    name, seed, phases = entry
    return tuple(
        (name, check.__name__.removeprefix(f"_{name}_"), seed, seeded, check)
        for seeded, check in phases
    )


def run_kit_case(
    store: Store,
    tmp_path: Path,
    seed: Callable[[Store], None],
    seeded: bool,
    check: Callable[[Store, Path], None],
) -> None:
    if seeded:
        seed(store)
    check(store, tmp_path)


def scoped_cases(metric: _Metric) -> list[Any]:
    return [
        pytest.param(
            metric,
            case[0],
            check,
            case[1:],
            id="-".join([metric.name, case[0], check.name, *(str(v) for v in case[1:])]),
        )
        for check in metric.checks
        for case in check.cases
    ]


def run_scoped_case(
    metric: _Metric,
    scope_name: str,
    check: _Check,
    extra: tuple[Any, ...],
    store: Store,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    scope = {**metric.scopes[scope_name], **(metric.extras or {}).get(scope_name, {})}
    values: dict[str, Any] = {
        "store": store,
        "scope": scope,
        "tmp_path": tmp_path,
        "capsys": capsys,
        **dict(zip(check.extra_names, extra, strict=True)),
    }
    params = signature(check.run).parameters
    if "world" in params:
        assert metric.seed_world is not None, metric.name
        values["world"] = metric.seed_world(store, scope, check.name)
    check.run(**{name: values[name] for name in params})
