"""Warranty/insurance trend seeders and shared trend assertions."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import pytest

from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from seeders import (
    CREATED,
    insert_asset,
    insert_category,
    insert_customer,
    insert_depot,
    insert_maintenance_order,
    insert_reservation,
    insert_returned_rental,
    stamp,
)

__all__ = [
    "TREND_APR_END_TEXT",
    "TREND_JUL_END",
    "TREND_JUL_END_TEXT",
    "TREND_MAY_END",
    "TREND_START",
    "TREND_START_TEXT",
    "assert_count_values",
    "assert_counts",
    "assert_customer_rate_filter_limit_single_rows",
    "assert_customer_rate_partial",
    "assert_direction_counts",
    "assert_empty_trend",
    "assert_entry_month_sums",
    "assert_fields",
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
    "assert_unknown_trend_filters",
    "book_asset_span",
    "customer_trend_rental",
    "direction_counts",
    "entry_codes",
    "hire_span",
    "insert_kit",
    "kit_trend_hire",
    "maintenance_span",
    "month_field",
    "offset_trend_report",
    "partial_trend_report",
    "read_only",
    "scoped",
    "seed_asset_trend_registry",
    "seed_customer_money_world",
    "seed_customer_rate_registry",
    "seed_discount_registry",
    "seed_trend_registry",
    "trend_scopes",
]

TREND_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
TREND_MAY_END = datetime(2026, 5, 1, tzinfo=timezone.utc)
TREND_JUL_END = datetime(2026, 7, 1, tzinfo=timezone.utc)
TREND_START_TEXT = "2026-01-01T00:00:00Z"
TREND_APR_END_TEXT = "2026-04-01T00:00:00Z"
TREND_JUL_END_TEXT = "2026-07-01T00:00:00Z"


def trend_scopes(
    category: tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]],
    depot: tuple[Callable[..., Any], Callable[..., Any], Callable[..., Any]],
) -> dict[str, dict[str, Any]]:
    """Scope spec for a category/depot trend pair: report/trend/rows plus names."""
    scopes: dict[str, dict[str, Any]] = {}
    for name, (report, trend, rows) in (("category", category), ("depot", depot)):
        other = "depot" if name == "category" else "category"
        scopes[name] = {
            "name": name,
            "report": report,
            "trend": trend,
            "rows": rows,
            "entries": "categories" if name == "category" else "depots",
            "code": f"{name}_code",
            "singular": name,
            "top": f"top_{name}",
            "not_found": f"{name}_not_found",
            "empty_reason": f"empty_{name}",
            "count": f"{name}_count",
            "active_count": f"active_{name}_count",
            "other": other,
            "cross_code": f"{other}_code",
            "cross_not_found": f"{other}_not_found",
        }
    return scopes


def scoped(scope: dict[str, Any], category: Any, depot: Any) -> Any:
    """The expected value for this scope: category's or depot's, as given."""
    return category if scope["name"] == "category" else depot


# fmt: off
def insert_kit(store: Store, code: str, asset_ids: Sequence[int]) -> int:
    """One kit over the given component assets, in register order."""
    sql = "INSERT INTO kits(code, name, created_at) VALUES (?, ?, ?)"
    cursor = store.connection.execute(sql, (code, f"Kit {code}", CREATED))
    kit_id = int(cursor.lastrowid or 0)
    for asset_id in asset_ids:
        sql = "INSERT INTO kit_items(kit_id, asset_id) VALUES (?, ?)"
        store.connection.execute(sql, (kit_id, asset_id))
    return kit_id
def month_field(months: Sequence[dict[str, Any]], field: str) -> list[Any]:
    """One field across a trend report's month entries, in month order."""
    return [month[field] for month in months]
def seed_discount_registry(store: Store) -> tuple[int, int, int, int]:
    """NORTH/SOUTH depots and POWER/TOOL categories, in that order."""
    return (insert_depot(store, "NORTH"), insert_depot(store, "SOUTH"),
            insert_category(store, "POWER"), insert_category(store, "TOOL"))
def seed_asset_trend_registry(store: Store, *, replacement: bool = False) -> tuple[int, ...]:
    """NORTH/SOUTH, POWER/TOOL, CUST-1 and GEN-1/GEN-2/SAW-1/OLD-1/IDLE-1.

    Returns customer, gen1, gen2, saw, old, idle in register order;
    ``replacement`` seeds the money worlds' replacement values instead
    of the register default every asset otherwise carries.
    """
    north, south, power, tool = seed_discount_registry(store)
    customer = insert_customer(store, "CUST-1")
    values = (1_000_000, 500_000, 300_000, 900_000, 0) if replacement else (900_000,) * 5
    gen1 = insert_asset(store, "GEN-1", north, power, replacement_cents=values[0])
    gen2 = insert_asset(store, "GEN-2", north, power, replacement_cents=values[1])
    saw = insert_asset(store, "SAW-1", south, tool, replacement_cents=values[2])
    old = insert_asset(store, "OLD-1", north, power, replacement_cents=values[3],
                       status="retired")
    idle = insert_asset(store, "IDLE-1", south, tool, replacement_cents=values[4])
    return customer, gen1, gen2, saw, old, idle
def seed_customer_rate_registry(store: Store) -> tuple[int, int, int, int, int]:
    """GEN-1/SAW-1 and ALPHA/BETA/blocked GAMMA/EMPTY, in register order."""
    north, south = insert_depot(store, "NORTH"), insert_depot(store, "SOUTH")
    power, lift = insert_category(store, "POWER"), insert_category(store, "LIFT")
    gen = insert_asset(store, "GEN-1", north, power)
    saw = insert_asset(store, "SAW-1", south, lift)
    alpha = insert_customer(store, "ALPHA")
    beta = insert_customer(store, "BETA")
    gamma = insert_customer(store, "GAMMA", blocked=1)
    insert_customer(store, "EMPTY")
    return gen, saw, alpha, beta, gamma
def seed_customer_money_world(store: Store, *, alpha: Sequence[int],
        beta: Sequence[int], gamma: Sequence[int], delta: Sequence[int],
        excluded_end: str, gamma_blocked: bool = False) -> Store:
    """ALPHA grows, BETA declines, GAMMA flat, DELTA one month, EPSILON none.

    ALPHA also carries a damage charge credited back and rental
    charges before the window and at its excluded end, as given.
    """
    first = insert_customer(store, "ALPHA")
    customer_trend_rental(store, first, [*monthly_rental_charges(list(alpha)), ("damage", 5000,
        "2026-02-06T09:00:00Z"), ("damage", -5000, "2026-02-07T09:00:00Z"), ("rental", 999999,
        "2025-12-31T23:59:59Z"), ("rental", 888888, excluded_end)])
    for code, amounts, blocked in (("BETA", beta, 0), ("GAMMA", gamma, int(gamma_blocked)),
            ("DELTA", delta, 0)):
        customer = insert_customer(store, code, blocked=blocked)
        customer_trend_rental(store, customer, monthly_rental_charges(list(amounts)))
    insert_customer(store, "EPSILON")
    return store
def assert_fields(entry: dict[str, Any], **expected: Any) -> None:
    """Exact field values for one report entry or totals mapping."""
    for field, value in expected.items():
        assert entry[field] == value, field


def direction_counts(**counts: int) -> dict[str, int]:
    """Exact direction-count mapping; every key named by the caller."""
    return counts
def assert_direction_counts(totals: dict[str, Any], **counts: int) -> None:
    """Exact direction-count mapping; every key named by the caller."""
    assert totals["direction_counts"] == counts
def assert_counts(totals: dict[str, Any], key: str, **counts: int) -> None:
    """Exact count mapping under ``key``; every key named by the caller."""
    assert totals[key] == counts
def assert_count_values(totals: dict[str, Any], key: str, **counts: int) -> None:
    """Exact named values of the count mapping under ``key``."""
    for name, value in counts.items():
        assert totals[key][name] == value, name
def assert_unknown_trend_filters(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, *entities: str) -> None:
    """Each named filter code NOPE refused as ``<entity>_not_found``."""
    for entity in entities:
        with pytest.raises(NotFoundError) as caught:
            report(store, start, end, **{f"{entity}_code": "NOPE"})
        assert caught.value.code == f"{entity}_not_found"
def partial_trend_report(report: Callable[..., dict[str, Any]], store: Store,
        **kwargs: Any) -> dict[str, Any]:
    """15 Jan to 15 Feb 2026: both edge months partial; returns it."""
    partial = report(store, "2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z", **kwargs)
    assert month_field(partial["months"], "complete") == [False, False]
    return partial
def offset_trend_report(report: Callable[..., dict[str, Any]], store: Store,
        **kwargs: Any) -> dict[str, Any]:
    """The Jan-Apr 2026 window spelled +02:00, naming plain UTC."""
    return report(store, "2026-01-01T02:00:00+02:00", "2026-05-01T02:00:00+02:00", **kwargs)
def assert_partial_offset_totals(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, **totals: Any) -> None:
    """15 Jan-15 Mar partial months, exact totals, +02:00 totals equal."""
    partial = report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z")
    assert_partial_months(partial, ["2026-01", "2026-02", "2026-03"], [False, True, False])
    assert_fields(partial["totals"], **totals)
    assert_offset_same_totals(report, store, start, end,
        "2026-01-01T02:00:00+02:00", "2026-07-01T02:00:00+02:00")
def assert_empty_trend(report: Callable[..., dict[str, Any]], store: Store, start: Any,
        end: Any, collection: str, **totals: Any) -> dict[str, Any]:
    """Empty store: no entries, exact named totals; returns the report."""
    empty = report(store, start, end)
    assert empty[collection] == []
    assert_fields(empty["totals"], **totals)
    return empty
def assert_offset_same_totals(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, offset_start: Any, offset_end: Any,
        **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The +02:00 spelling of the window starts and totals exactly plain."""
    offset = report(store, offset_start, offset_end, **kwargs)
    plain = report(store, start, end, **kwargs)
    assert offset["starts_at"] == plain["starts_at"]
    assert offset["totals"] == plain["totals"]
    return offset, plain
def assert_partial_months(report: dict[str, Any], labels: list[str],
        complete: list[bool], key: str = "months") -> None:
    """Exact month labels and completeness flags, in month order."""
    assert month_field(report[key], "label") == labels
    assert month_field(report[key], "complete") == complete
def assert_trend_rows_refuse_foreign(rows_fn: Callable[..., Any], collection: str,
        key: str, code: str = "X") -> None:
    """Rows refuse an empty report and a foreign entry, typed bad_report."""
    for foreign in ({}, {collection: [{key: code}]}):
        with pytest.raises(ValidationError) as caught:
            rows_fn(foreign)
        assert caught.value.code == "bad_report"
def seed_trend_registry(store: Store, depots: Sequence[str] = (), categories: Sequence[str] = (),
    customers: Sequence[Any] = (), assets: Sequence[tuple[Any, ...]] = (), kits: Sequence[tuple[str,
    Sequence[str]]] = ()) -> dict[str, int]:
    """Depots, categories, customers, assets by code; ids keyed by code.

    Customers are codes or ``(code, blocked)``; assets are
    ``(code, depot_code, category_code)`` or with a fourth status.
    """
    ids: dict[str, int] = {}
    if assets and isinstance(assets[0], str):
        assets = (assets,)
    if kits and isinstance(kits[0], str):
        kits = (kits,)
    for code in depots:
        ids[code] = insert_depot(store, code)
    for code in categories:
        ids[code] = insert_category(store, code)
    for customer in customers:
        code, blocked = customer if isinstance(customer, tuple) else (customer, 0)
        ids[code] = insert_customer(store, code, blocked=blocked)
    for asset in assets:
        code, depot, category = asset[:3]
        status = asset[3] if len(asset) > 3 else "available"
        ids[code] = insert_asset(store, code, ids[depot], ids[category], status=status)
    for code, members in kits:
        ids[code] = insert_kit(store, code, [ids[member] for member in members])
    return ids

def entry_codes(report: dict[str, Any], collection: str, key: str) -> list[Any]:
    """Entry codes of one report collection, in report order."""
    return [entry[key] for entry in report[collection]]
@contextmanager
def read_only(store: Store) -> Iterator[None]:
    """The wrapped report writes no audit row."""
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    before = int(row["n"]) if row is not None else 0
    yield
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None and int(row["n"]) == before
def assert_rows_sum(rows: Sequence[dict[str, Any]], field: str, total: int,
        count: int | None = None) -> None:
    """Entity-month rows: exact count when given, field summing to total."""
    if count is not None:
        assert len(rows) == count
    assert sum(int(row[field]) for row in rows) == total

def hire_span(store: Store, rental_id: int, customer: int, assets: Sequence[int],
        checked_out_at: str, due_at: str, held: int = 0, **kwargs: int) -> None:
    """One returned hire over an explicit span, deposit held ``held``."""
    insert_returned_rental(store, rental_id, customer, assets,
        checked_out_at=checked_out_at, due_at=due_at, deposit_held_cents=held, **kwargs)
def maintenance_span(store: Store, asset: int, starts_at: str, ends_at: str,
        status: str, cost_cents: int) -> None:
    """One maintenance order over an explicit span."""
    insert_maintenance_order(store, asset, starts_at, status, cost_cents, ends_at=ends_at)


def kit_trend_hire(store: Store, reservation_id: int, asset_ids: list[int],
        charges: list[tuple[str, int, datetime]]) -> None:
    """One fulfilled reservation, its rental, and charges as given."""
    def jan(day: int) -> str:
        return stamp(datetime(2026, 1, day, 9, tzinfo=timezone.utc))
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
            "VALUES (?, 1, ?, ?, 'fulfilled', ?)", (reservation_id, jan(2), jan(4), CREATED))
        conn.executemany(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)",
            [(reservation_id, asset_id) for asset_id in asset_ids])
        conn.execute(
            "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
            "status, created_at) VALUES (?, ?, ?, ?, ?, 'returned', ?)",
            (reservation_id, reservation_id, jan(2), jan(4), jan(4), CREATED))
        conn.executemany(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            [(reservation_id, kind, amount, stamp(created)) for kind, amount, created in charges])
def customer_trend_rental(store: Store, customer_id: int,
        charges: list[tuple[str, int, str]]) -> None:
    """One rental carrying charges billed across several months."""
    created = "2025-12-01T00:00:00Z"
    cursor = store.connection.execute(
        "INSERT INTO reservations(customer_id, starts_at, ends_at, status, "
        "quoted_cents, created_at) VALUES (?, '2026-01-02T09:00:00Z', "
        "'2026-01-09T09:00:00Z', 'fulfilled', 0, ?)", (customer_id, created))
    reservation_id = int(cursor.lastrowid or 0)
    cursor = store.connection.execute(
        "INSERT INTO rentals(reservation_id, checked_out_at, due_at, returned_at, "
        "status, created_at) VALUES (?, '2026-01-02T09:00:00Z', "
        "'2026-01-09T09:00:00Z', '2026-01-09T09:00:00Z', 'returned', ?)",
        (reservation_id, created))
    rental_id = int(cursor.lastrowid or 0)
    for kind, amount, created_at in charges:
        store.connection.execute(
            "INSERT INTO charges(rental_id, kind, amount_cents, created_at) VALUES (?, ?, ?, ?)",
            (rental_id, kind, amount, created_at))
def monthly_rental_charges(amounts: list[int]) -> list[tuple[str, int, str]]:
    """Rental charges on the 5th of each month from January, skipping zeros."""
    return [("rental", amount, f"2026-{month:02d}-05T09:00:00Z")
            for month, amount in enumerate(amounts, start=1) if amount]
def book_asset_span(store: Store, customer: int, asset: int, starts_at: str,
        ends_at: str, *, status: str = "confirmed") -> None:
    """One reservation of one asset over an explicit span."""
    insert_reservation(store, customer, [(asset, 10_000)], starts_at=starts_at,
        ends_at=ends_at, status=status, quoted_cents=10_000)

def assert_profit_partial_offset(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, fleet_field: str, *, totals_field: str | None = None,
        totals_value: int | None = None, **kwargs: Any) -> None:
    """15 Jan-1 Apr partial window with a zero January fleet field; the
    +02:00 spelling of the full window totals and starts exactly plain."""
    from datetime import timedelta
    partial = report(store, datetime(2026, 1, 15, tzinfo=timezone.utc),
        datetime(2026, 4, 1, tzinfo=timezone.utc), **kwargs)
    assert month_field(partial["months"], "complete") == [False, True, True]
    assert partial["fleet_months"][0][fleet_field] == 0
    if totals_field is not None:
        assert partial["totals"][totals_field] == totals_value
    offset = timezone(timedelta(hours=2))
    shifted = report(store, start.astimezone(offset), end.astimezone(offset), **kwargs)
    assert shifted["totals"] == report(store, start, end, **kwargs)["totals"]
    assert shifted["starts_at"] == "2026-01-01T00:00:00Z"
def assert_customer_rate_filter_limit_single_rows(report: Callable[..., dict[str, Any]],
    single: Callable[..., dict[str, Any]], rows_fn: Callable[..., list[dict[str, Any]]],
    store: Store, start: Any, end: Any, *, count_field: str, bad_field: str, no_direction: str,
    money_field: str | None = None, money_total: int | None = None) -> None:
    """Customer rate world filtered by depot/category, limited, single and
    rows: NORTH 62/23, LIFT 60/21, fleet bad 44 of 122, BETA rank 2."""
    north = report(store, start, end, depot_code="NORTH")
    assert_fields(north["totals"], **{count_field: 62, bad_field: 23})
    beta = next(e for e in north["customers"] if e["customer_code"] == "BETA")
    assert beta["direction"] == no_direction
    lift = report(store, start, end, category_code="LIFT")
    assert_fields(lift["totals"], **{count_field: 60, bad_field: 21})
    limited = report(store, start, end, limit=2)
    assert entry_codes(limited, "customers", "customer_code") == ["ALPHA", "BETA"]
    assert limited["totals"][bad_field] == 44
    found = single(store, "BETA", start, end)
    assert_fields(found, rank=2, direction="strong_improving",
        **{f"fleet_{bad_field}": 44})
    with pytest.raises(NotFoundError) as caught:
        single(store, "NOPE", start, end)
    assert caught.value.code == "customer_not_found"
    rows = rows_fn(report(store, start, end))
    assert len(rows) == 24
    assert_rows_sum(rows, count_field, 122)
    assert_rows_sum(rows, bad_field, 44)
    if money_field is not None:
        assert_rows_sum(rows, money_field, money_total or 0)
    for foreign in ({"customers": "nope"}, {"customers": [{"customer_code": "X"}]}):
        with pytest.raises(ValidationError) as caught:
            rows_fn(foreign)
        assert caught.value.code == "bad_report"
def assert_scoped_rate_filter_limit_single_rows(store: Store, scope: dict[str, Any], start: Any,
    end: Any, *, count_field: str, bad_field: str, no_direction: str, reasons: bool = False,
    empty_count: bool = False, money_field: str | None = None, money_total: int | None = None,
    branch_totals: dict[str, dict[str, int]] | None = None) -> list[dict[str, Any]]:
    """Scoped rate world filtered across scopes, limited, single and rows:
    the POWER/NORTH half holds 12 counted, 6 bad; fleet bad 12, rank 2."""
    category = scope["name"] == "category"
    filtered = scope["report"](store, start, end,
        **({"depot_code": "NORTH"} if category else {"category_code": "POWER"}))
    entries = {e[scope["code"]]: e for e in filtered[scope["entries"]]}
    first, second = ("POWER", "TOOL") if category else ("NORTH", "SOUTH")
    assert entries[first][count_field] == 12 and entries[first][bad_field] == 6
    if empty_count and not category:
        assert entries[second][count_field] == 0
    assert entries[second]["direction"] == no_direction
    if reasons and category:
        assert entries[second]["reasons"] == [no_direction]
    assert filtered["totals"][count_field] == 12
    assert filtered["totals"][bad_field] == 6
    for field, value in (branch_totals or {}).get(scope["name"], {}).items():
        assert filtered["totals"][field] == value
    limited = scope["report"](store, start, end, limit=1)
    assert [e[scope["code"]] for e in limited[scope["entries"]]] == [first]
    assert limited["totals"][bad_field] == 12
    single = scope["trend"](store, scoped(scope, "TOOL", "SOUTH"), start, end)
    assert single["rank"] == 2 and single[f"fleet_{bad_field}"] == 12
    with pytest.raises(NotFoundError) as caught:
        scope["trend"](store, "NOPE", start, end)
    assert caught.value.code == scope["not_found"]
    rows = scope["rows"](scope["report"](store, start, end))
    assert len(rows) == scoped(scope, 18, 24)
    assert sum(int(row[bad_field]) for row in rows) == 12
    if money_field is not None:
        assert sum(int(row[money_field]) for row in rows) == money_total
    assert rows[0][scope["code"]] == first and rows[0]["label"] == "2026-01"
    assert_trend_rows_refuse_foreign(scope["rows"], scope["entries"], scope["code"])
    return rows
def assert_trend_limited(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, collection: str, key: str, codes: list[Any], *,
        count_field: str | None = None, count: Any = None,
        totals: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """Limit caps the list only: exact codes, truncated, fleet totals."""
    limited = report(store, start, end, **kwargs)
    assert entry_codes(limited, collection, key) == codes
    assert limited["truncated"] is True
    if count_field is not None:
        assert limited[count_field] == count
    if totals:
        assert_fields(limited["totals"], **totals)
    return limited
def assert_entry_month_sums(entries: dict[str, Any], field: str, each: Any,
        months: int = 6) -> None:
    """Entry months reconcile: every month sums to ``each``."""
    for position in range(months):
        assert sum(entry["months"][position][field]
                   for entry in entries.values()) == each
def assert_trend_single(single: Callable[..., dict[str, Any]], store: Store,
        code: str, start: Any, end: Any, entity: str, key: str, rank: int, *,
        totals: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
    """One entity by code: exact code and fleet rank, fleet totals."""
    found = single(store, code, start, end, **kwargs)
    assert found[entity][key] == code
    assert found[entity]["rank"] == rank
    if totals:
        assert_fields(found["totals"], **totals)
    return found


def assert_trend_unknown(store: Store, start: Any, end: Any, code: str, *, single: Callable[...,
    Any] | None = None, entity: str | None = None, report: Callable[..., Any] | None = None,
    filters: Sequence[str] = (), **kwargs: Any) -> None:
    """Unknown code refused by name, as entity and as each named filter."""
    if single is not None:
        with pytest.raises(NotFoundError) as caught:
            single(store, code, start, end, **kwargs)
        assert caught.value.code == f"{entity}_not_found"
    for name in filters:
        with pytest.raises(NotFoundError) as caught:
            report(store, start, end, **{f"{name}_code": code}, **kwargs)  # type: ignore[misc]
        assert caught.value.code == f"{name}_not_found"


def assert_trend_partial(report: Callable[..., dict[str, Any]], store: Store,
        fleet_field: str | None = None, fleet_values: list[Any] | None = None,
        labels: bool = True, **kwargs: Any) -> dict[str, Any]:
    """15 Jan to 15 Mar: partial edge months, exact fleet field values."""
    partial = report(store, "2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z", **kwargs)
    if labels:
        assert month_field(partial["months"], "month") == ["2026-01", "2026-02", "2026-03"]
    assert month_field(partial["months"], "complete") == [False, True, False]
    if fleet_field is not None:
        assert month_field(partial["fleet_months"], fleet_field) == fleet_values
    return partial
def assert_trend_offset_exact(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, offset_start: Any, offset_end: Any,
        starts_at: str, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """The offset spelling starts at ``starts_at`` and totals exactly plain."""
    offset, plain = assert_offset_same_totals(report, store, start, end,
        offset_start, offset_end, **kwargs)
    assert plain["starts_at"] == starts_at
    return offset, plain
def assert_customer_rate_partial(report: Callable[..., dict[str, Any]], store: Store,
        rate_field: str) -> None:
    """15 Jan-15 Mar: January cohort falls before the window opens."""
    partial = assert_trend_partial(report, store, labels=False)
    assert month_field(partial["months"], "returns") == [0, 20, 20]
    assert partial["months"][0][rate_field] is None

# fmt: on
