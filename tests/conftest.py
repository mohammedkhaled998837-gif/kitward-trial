"""Shared fixtures and helpers; seeders and CLI drivers re-exported.

The schema is built once per session by the real ``Store.open`` (all
numbered migrations), and every test receives its own clean copy of that
database through ``Connection.backup`` into its own file. Rebuilding every
migration for every test was the bulk of the suite's run time; a backup
copy carries the identical schema and seed rows. Tests that exercise
migrations or opening a new database file call ``Store.open`` themselves
and still build from scratch.
"""

from __future__ import annotations

import calendar
import json
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

# fmt: off
from cli_drivers import (
    CLI_ACTOR,
    DRILL_CLI_ASSET,
    GENERATOR_CLI_ASSET,
    WIDE_REPORT_WINDOW,
    Capsys,
    add_asset_cli,
    add_category_cli,
    add_customer_cli,
    add_depot_cli,
    assign_customer_group_cli,
    balances_row_cli,
    cancel_reservation_cli,
    charge_rental_cli,
    checkout_cli,
    claim_summary_cli,
    cli_ok,
    complete_delivery_cli,
    complete_maintenance_cli,
    confirm_reservation_cli,
    confirm_reservation_result_cli,
    create_kit_cli,
    create_payment_plan_cli,
    create_reservation_cli,
    create_service_plan_cli,
    customer_balance_cli,
    deliver_rental_cli,
    dispatch_transfer_cli,
    doctor_report_cli,
    extend_rental_cli,
    group_balances_cli,
    handover_cli,
    hire_cli,
    hire_february_cli,
    import_customers_cli,
    insurance_claim_summary_cli,
    join_waitlist_cli,
    maintenance_forecast_cli,
    missing_documents_cli,
    missing_photos_cli,
    outstanding_balances_cli,
    pay_payment_plan_cli,
    pay_rental_cli,
    payment_reminder_schedule_cli,
    plan_transfer_cli,
    quote_reservation_cli,
    receive_one_asset_cli,
    receive_transfer_cli,
    record_quote_cli,
    refund_deposit_cli,
    register_document_cli,
    register_photo_cli,
    report_cli,
    return_rental_cli,
    revenue_report_cli,
    rows_by_code,
    run_cli,
    run_cli_json,
    run_cli_json_raw,
    schedule_delivery_cli,
    schedule_maintenance_cli,
    seed_cli,
    settle_damage_claim_cli,
    settle_rental_cli,
    shop_set_cli,
    show_invoice_cli,
    show_rental_cli,
    show_reservation_cli,
    start_maintenance_cli,
    stocktake_cli,
    totals_by_kind,
    turnaround_ready_cli,
    utilization_report_cli,
    window_cli_args,
    write_import_file,
    write_json_file,
)
from kitward import asset_photos as photos
from kitward import bookings, ledger, quotes
from kitward.errors import NotFoundError, ValidationError
from kitward.private_file import create_private_file
from kitward.store import Store
from seeders import (
    CREATED,
    START,
    UTC,
    at,
    delivery_rental,
    ensure_depot_category,
    insert_asset,
    insert_category,
    insert_charge,
    insert_customer,
    insert_depot,
    insert_maintenance,
    insert_maintenance_order,
    insert_payment,
    insert_purchase_order,
    insert_reservation,
    insert_returned_rental,
    insert_transfer,
    insert_vendor,
    make_asset,
    seed_fleet,
    seed_maintenance_orders,
    seed_purchase_orders,
    seed_registry_fleet,
    set_asset_status,
    set_reservation_status,
    stamp,
)
from trend_seeders import (
    TREND_APR_END_TEXT,
    TREND_JUL_END,
    TREND_JUL_END_TEXT,
    TREND_MAY_END,
    TREND_START,
    TREND_START_TEXT,
    assert_count_values,
    assert_counts,
    assert_customer_rate_filter_limit_single_rows,
    assert_customer_rate_partial,
    assert_direction_counts,
    assert_empty_trend,
    assert_entry_month_sums,
    assert_fields,
    assert_offset_same_totals,
    assert_partial_offset_totals,
    assert_profit_partial_offset,
    assert_rows_sum,
    assert_trend_rows_refuse_foreign,
    assert_unknown_trend_filters,
    direction_counts,
    entry_codes,
    hire_span,
    insert_kit,
    maintenance_span,
    month_field,
    offset_trend_report,
    partial_trend_report,
    read_only,
    seed_asset_trend_registry,
    seed_customer_money_world,
    seed_customer_rate_registry,
    seed_discount_registry,
    seed_trend_registry,
)

__all__ = [
    "CLI_ACTOR",
    "CREATED",
    "DRILL_CLI_ASSET",
    "GENERATOR_CLI_ASSET",
    "START",
    "TREND_APR_END_TEXT",
    "TREND_JUL_END",
    "TREND_JUL_END_TEXT",
    "TREND_MAY_END",
    "TREND_START",
    "TREND_START_TEXT",
    "UTC",
    "WIDE_REPORT_WINDOW",
    "BrokenTz",
    "Capsys",
    "OffsetlessTz",
    "TextOffsetTz",
    "WideTz",
    "add_asset_cli",
    "add_category_cli",
    "add_customer_cli",
    "add_depot_cli",
    "all_tables_snapshot",
    "assert_count_values",
    "assert_counts",
    "assert_customer_rate_filter_limit_single_rows",
    "assert_customer_rate_partial",
    "assert_depot_cli_law",
    "assert_depot_rows",
    "assert_depot_window_validation",
    "assert_direction_counts",
    "assert_empty_trend",
    "assert_entry_month_sums",
    "assert_fields",
    "assert_growth_validation",
    "assert_month_fields",
    "assert_offset_report_read_only",
    "assert_offset_same_totals",
    "assert_offset_window_equivalent",
    "assert_partial_offset_totals",
    "assert_payment_totals_reconcile",
    "assert_profit_partial_offset",
    "assert_refusals",
    "assert_risk_empty",
    "assert_risk_limit_rows",
    "assert_risk_offset_read_only",
    "assert_risk_single",
    "assert_rows_sum",
    "assert_single_asset_cli_law",
    "assert_trend_rows_refuse_foreign",
    "assert_trend_validation",
    "assert_trend_validation_seeded",
    "assert_unknown_trend_filters",
    "assert_validation_refusals",
    "asset_entry",
    "asset_row",
    "assign_customer_group_cli",
    "at",
    "audit_actions",
    "audit_count",
    "audit_row",
    "balance_cents",
    "balances_row_cli",
    "bare_rental_row",
    "blocked_customer_row",
    "by_code",
    "cancel_reservation_cli",
    "charge_pairs",
    "charge_rental_cli",
    "charge_row",
    "charges_by_kind",
    "charges_for",
    "checkout_cli",
    "claim_summary_cli",
    "cleaned_label",
    "clear_env",
    "cli_ok",
    "complete_delivery_cli",
    "complete_maintenance_cli",
    "complete_maintenance_order",
    "confirm_ok",
    "confirm_reservation_cli",
    "confirm_reservation_result_cli",
    "count_snapshot",
    "create_kit_cli",
    "create_payment_plan_cli",
    "create_reservation_cli",
    "create_service_plan_cli",
    "customer_balance_cli",
    "customer_rental_row",
    "customers_by_code",
    "dated_charge_row",
    "default_quote",
    "deliver_rental_cli",
    "delivery_rental",
    "depot_rental_row",
    "depot_small_store",
    "depreciation_valuation",
    "direction_counts",
    "dispatch_transfer_cli",
    "doctor_report_cli",
    "document_world",
    "empty_trend_report",
    "ensure_depot_category",
    "entry_codes",
    "explicit_kit_reservation_row",
    "extend_rental_cli",
    "february_ledger",
    "february_payment_row",
    "forecast_reservation_row",
    "fraction_2dp",
    "fraction_2dp_or_none",
    "fulfilled_rental_row",
    "group_balances_cli",
    "growth_percent_2dp",
    "half_up_fraction",
    "handover_cli",
    "hire_and_settle_cli",
    "hire_cli",
    "hire_february_cli",
    "hire_span",
    "import_customers_cli",
    "insert_asset",
    "insert_audit_row",
    "insert_categories",
    "insert_category",
    "insert_charge",
    "insert_customer",
    "insert_depot",
    "insert_depots",
    "insert_kit",
    "insert_maintenance",
    "insert_maintenance_order",
    "insert_payment",
    "insert_purchase_order",
    "insert_reservation",
    "insert_returned_rental",
    "insert_still_out_hire",
    "insert_transfer",
    "insert_vendor",
    "inspection_row",
    "instant_charge_row",
    "insurance_claim_summary_cli",
    "join_waitlist_cli",
    "kit_reservation_row",
    "maintenance_forecast_cli",
    "maintenance_order_row",
    "maintenance_span",
    "make_asset",
    "margin_rental_row",
    "md_h",
    "median_of",
    "merged_seconds",
    "missing_documents_cli",
    "missing_photos_cli",
    "money_text",
    "month_field",
    "offset_trend_report",
    "order_row",
    "outstanding_balances_cli",
    "parse_instant",
    "partial_trend_report",
    "pay_payment_plan_cli",
    "pay_rental_cli",
    "payment_reminder_schedule_cli",
    "payment_row",
    "per_day_2dp",
    "percent_2dp",
    "photo_marker_row",
    "photo_rental_row",
    "plan_transfer_cli",
    "profitability_rollup",
    "quote_reservation_cli",
    "raises_code",
    "rate_world",
    "ratio_2dp",
    "read_only",
    "receive_one_asset_cli",
    "receive_transfer_cli",
    "record_quote_cli",
    "refund_deposit_cli",
    "register_document_cli",
    "register_photo_cli",
    "registered_customer_row",
    "rental_charge_row",
    "rental_row",
    "report_by_code",
    "report_cli",
    "reservation_audit_row",
    "reservation_row",
    "return_rental_cli",
    "returned_rental_world",
    "revenue_report_cli",
    "round_half_away",
    "rounded_fraction",
    "rows_by_code",
    "run_cli",
    "run_cli_json",
    "run_cli_json_raw",
    "schedule_delivery_cli",
    "schedule_maintenance_cli",
    "seed_asset_trend_registry",
    "seed_cli",
    "seed_customer_money_world",
    "seed_customer_rate_registry",
    "seed_depot_cli_hires",
    "seed_depot_survey_world",
    "seed_discount_registry",
    "seed_fleet",
    "seed_maintenance_orders",
    "seed_monthly_damage_hires",
    "seed_purchase_orders",
    "seed_registry_fleet",
    "seed_trend_registry",
    "seeded_fleet_store",
    "seeded_kit_fleet_store",
    "service_plan_row",
    "set_asset_status",
    "set_reservation_status",
    "settle_damage_claim_cli",
    "settle_rental_cli",
    "shared_ledger_cli",
    "shop_set_cli",
    "show_invoice_cli",
    "show_rental_cli",
    "show_reservation_cli",
    "staffing_rental_row",
    "stamp",
    "stamp_or_none",
    "stamp_utc",
    "start_maintenance_cli",
    "statement_charge_cents",
    "statement_settlement_effect_cents",
    "stocktake_cli",
    "tables_snapshot",
    "totals_by_kind",
    "turnaround_ready_cli",
    "unchanged",
    "utilization_report_cli",
    "window_cli_args",
    "write_import_file",
    "write_json_file",
    "ymd_h",
]
# fmt: on


@pytest.fixture(scope="session", autouse=True)
def desk_clock() -> None:
    """Run the whole suite on the desk clock, any day it is run.

    ``tests/desk_day.py`` is the one mechanism: its clock starts on
    2026-12-31 and runs at normal speed, and installing it points
    the program's one time source (``utc_now``, the direct
    ``datetime.now`` calls, and the pinned shop day) at that clock
    for the session. A test of the future-refusal rule overrides
    the shop-day pin with its own day by mock; the override is
    applied after this install and restored to the pin.
    """
    import desk_day

    desk_day.install()


@pytest.fixture(scope="session")
def template_store(desk_clock: None) -> Iterator[Store]:
    """The fully migrated database, built once and only ever copied."""
    opened = Store.open(":memory:")
    yield opened
    opened.close()


@pytest.fixture()
def store(tmp_path: Path, template_store: Store) -> Iterator[Store]:
    target = tmp_path / "kitward.db"
    # Owner-only before SQLite writes into it, as Store.open creates it.
    create_private_file(target)
    connection = sqlite3.connect(str(target), isolation_level=None)
    connection.row_factory = sqlite3.Row
    template_store.connection.backup(connection)
    # The same PRAGMAs Store.open applies to a fresh database.
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    for sidecar in (Path(f"{target}-wal"), Path(f"{target}-shm")):
        if sidecar.exists():
            sidecar.chmod(sidecar.stat().st_mode & 0o700)
    opened = Store(connection, target)
    yield opened
    opened.close()


@pytest.fixture()
def db(tmp_path: Path) -> str:
    """Path of a fresh database file, for CLI scenario tests."""
    return str(tmp_path / "kitward.db")


@pytest.fixture()
def actor() -> str:
    return "tester"


@pytest.fixture()
def screen(tmp_path: Path) -> Any:
    """The money-screens counter shop: registry and CUST-1 imported."""
    from money_screen_helpers import money_shop

    return money_shop(tmp_path)


def _rows_for(store: Store, sql: str, *params: object) -> list[dict[str, Any]]:
    """Rows for one bound-parameter query, oldest first by construction."""
    return store.fetch_all(sql, params)


def audit_actions(store: Store, entity: str, entity_id: int) -> list[str]:
    """Audit action names for one entity, in the order they happened."""
    sql = "SELECT action FROM audit_log WHERE entity = ? AND entity_id = ? ORDER BY id"
    rows = _rows_for(store, sql, entity, entity_id)
    return [str(row["action"]) for row in rows]


def charges_for(store: Store, rental_id: int) -> list[dict[str, object]]:
    """Charge rows for one rental, oldest first."""
    sql = "SELECT kind, amount_cents, note FROM charges WHERE rental_id = ? ORDER BY id"
    return _rows_for(store, sql, rental_id)


@contextmanager
def raises_code(
    error: type[Exception],
    code: str,
    *,
    exit_status: int | None = None,
    short: bool = False,
) -> Iterator[Any]:
    """Assert a typed refusal: the exception type and its stable code.

    With ``short``, the refusal message must also stay under 300
    characters, however hostile the refused input was.
    """
    with pytest.raises(error) as caught:
        yield caught
    assert caught.value.code == code
    if exit_status is not None:
        assert caught.value.exit_status == exit_status
    if short:
        assert len(str(caught.value)) < 300


def balance_cents(store: Store, customer_code: str = "CUST-1") -> int:
    """The customer's settlement balance, the assertion most money tests make."""
    return ledger.customer_balance_cents(store, customer_code)


def charge_pairs(charges: Sequence[dict[str, Any]]) -> list[tuple[str, int]]:
    """(kind, amount) pairs for exact charge-list assertions."""
    return [(str(charge["kind"]), int(charge["amount_cents"])) for charge in charges]


def confirm_ok(store: Store, actor: str, reservation_id: int) -> dict[str, Any]:
    """Confirm a reservation and assert it landed confirmed."""
    confirmed = bookings.confirm_reservation(store, actor, reservation_id)
    assert confirmed["status"] == "confirmed"
    return confirmed


def audit_count(store: Store) -> int:
    """Total audit rows, for read-only proofs."""
    row = store.fetch_one("SELECT COUNT(*) AS n FROM audit_log")
    assert row is not None
    return int(row["n"])


@contextmanager
def unchanged(store: Store, probe: Callable[[Store], Any]) -> Iterator[Any]:
    """Assert a read-only probe (audit count, snapshot) does not move.

    Yields the opening probe value, for assertions midway through.
    """
    before = probe(store)
    yield before
    assert probe(store) == before


def count_snapshot(store: Store, *tables: str) -> tuple[int, ...]:
    """Row count of each named table, in the order named."""
    counts = []
    for table in tables:
        row = store.fetch_one(f"SELECT COUNT(*) AS n FROM {table}")  # noqa: S608
        assert row is not None
        counts.append(int(row["n"]))
    return tuple(counts)


def all_tables_snapshot(store: Store) -> tuple[tuple[str, list[dict[str, Any]]], ...]:
    """Every table in the database with all its rows, tables by name."""
    query = "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    tables = [str(row["name"]) for row in store.fetch_all(query + " ORDER BY name")]
    return tuple(
        (name, store.fetch_all(f'SELECT * FROM "{name}"'))  # noqa: S608
        for name in tables
    )


@pytest.fixture()
def seeded_fleet_store(store: Store) -> Store:
    """The standard seeded fleet, under each module's own fixture name."""
    seed_fleet(store)
    return store


def insert_depots(store: Store, *codes: str) -> tuple[int, ...]:
    """Seed depots in order, returning their ids in the same order."""
    return tuple(insert_depot(store, code) for code in codes)


def insert_categories(store: Store, *codes: str) -> tuple[int, ...]:
    """Seed categories in order, returning their ids in the same order."""
    return tuple(insert_category(store, code) for code in codes)


@pytest.fixture()
def seeded_kit_fleet_store(store: Store) -> Store:
    """The seeded fleet with kits, under each module's own fixture name."""
    seed_fleet(store, kits=True)
    return store


def money_text(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole}.{part:02d}"


def customers_by_code(report: dict[str, object]) -> dict[str, dict[str, object]]:
    """Customer report rows keyed by customer code."""
    customers = report["customers"]
    assert isinstance(customers, list)
    return {str(row["customer_code"]): row for row in customers}


def fraction_2dp(value: Any) -> float:
    """Exact fraction presented at two decimals, half away from zero."""
    scaled = abs(value * 100)
    whole = (2 * scaled.numerator + scaled.denominator) // (2 * scaled.denominator)
    return (-whole if value < 0 else whole) / 100


def fraction_2dp_or_none(value: Any) -> float | None:
    """fraction_2dp for reports that present a missing ratio as None."""
    return None if value is None else fraction_2dp(value)


def round_half_away(value: Any) -> int:
    """Exact fraction rounded to a whole number, halves away from zero."""
    mag = abs(value)
    return (-1 if value < 0 else 1) * (
        (2 * mag.numerator + mag.denominator) // (2 * mag.denominator)
    )


def ymd_h(y: int, m: int, d: int, h: int = 9, s: int = 0) -> datetime:
    return datetime(y, m, d, h, 0, s, tzinfo=UTC)


def md_h(m: int, d: int, h: int = 9, mi: int = 0, s: int = 0, y: int = 2026) -> datetime:
    return datetime(y, m, d, h, mi, s, tzinfo=UTC)


def percent_2dp(part: Any, total: Any) -> float | None:
    """part as a percent of total at two decimals, half away from zero."""
    return None if total <= 0 else fraction_2dp(Fraction(part * 100, total))


def ratio_2dp(part: Any, whole: Any) -> float | None:
    """part over whole at two decimals, half away from zero."""
    return None if whole <= 0 else fraction_2dp(Fraction(part, whole))


def per_day_2dp(cents: Any, seconds: Any) -> float | None:
    """Cents per day over a span of seconds, at two decimals."""
    return ratio_2dp(cents * 86400, seconds)


def growth_percent_2dp(current: Any, prior: Any) -> float | None:
    """Growth from prior to current as a percent, at two decimals."""
    return percent_2dp(current - prior, prior)


def stamp_or_none(moment: datetime | None) -> str | None:
    """The stored spelling of an instant, or None for no instant."""
    return None if moment is None else stamp(moment)


def stamp_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def asset_entry(report: dict[str, Any], code: str) -> dict[str, Any]:
    return next(asset for asset in report["assets"] if asset["asset_code"] == code)


def reservation_audit_row(
    store: Store, action: str, reservation_id: int, detail: str, created_at: str
) -> None:
    audit_row(store, action, "reservation", reservation_id, detail, created_at)


def charge_row(
    store: Store,
    rental_id: int,
    kind: str,
    amount_cents: int,
    created_at: str = "2026-02-15T09:00:00Z",
    note: str = "",
) -> None:
    """One raw charge row at an exact instant, note spelled out."""
    store.connection.execute(
        "INSERT INTO charges(rental_id, kind, amount_cents, note, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (rental_id, kind, amount_cents, note, created_at),
    )


def dated_charge_row(store: Store, rental_id: int, kind: str, cents: int, *, days: float) -> None:
    charge_row(store, rental_id, kind, cents, stamp(START + timedelta(days=days)))


def add_months(when: datetime, months: int) -> datetime:
    """Calendar months after ``when``, day clamped to the month's end."""
    year, month = divmod(when.year * 12 + (when.month - 1) + months, 12)
    day = min(when.day, calendar.monthrange(year, month + 1)[1])
    return when.replace(year=year, month=month + 1, day=day)


def default_quote(store: Store, **overrides: Any) -> dict[str, Any]:
    """The standard GEN-1 quote request, with per-test overrides."""
    request: dict[str, Any] = {
        "customer_code": "CUST-1",
        "starts_at": START,
        "ends_at": at(days=2),
        "asset_codes": ["GEN-1"],
        "now": datetime(2026, 1, 20, 12, 0, tzinfo=UTC),
    }
    request.update(overrides)
    return quotes.quote_reservation(store, **request)


def assert_depot_window_validation(
    report: Callable[..., dict[str, Any]],
    world: Store,
    *,
    extra_bad_windows: Sequence[tuple[datetime, datetime]] = (),
    offsetless: bool = False,
) -> None:
    """Window, instant and limit refusals for a depot report over START..+10d."""
    end = START + timedelta(days=10)
    for starts_at, ends_at in ((end, START), (START, START), *extra_bad_windows):
        with raises_code(ValidationError, "bad_window"):
            report(world, starts_at, ends_at)
    bad_instants: list[Any] = [START.replace(tzinfo=None)]
    if offsetless:
        bad_instants.append(START.replace(tzinfo=OffsetlessTz()))
    bad_instants += [START + timedelta(microseconds=1), "2026-02-02T09:00:00.500Z"]
    for bad in bad_instants:
        with raises_code(ValidationError, "bad_time"):
            report(world, bad, end)
    for bad_limit in (0, -1, 1001, True):
        with raises_code(ValidationError, "bad_int"):
            report(world, START, end, limit=bad_limit)
    # Absurd digit counts are refused without rendering the value.
    with raises_code(ValidationError, "bad_int"):
        report(world, START, end, limit=10**5000)
    aware = datetime(2026, 2, 2, 9, 0, tzinfo=timezone.utc)
    assert report(world, aware, end)["depot_count"] == 4


def merged_seconds(intervals: Iterable[tuple[datetime, datetime]]) -> int:
    """Covered seconds of the intervals, overlaps counted once."""
    total = 0
    current: list[datetime] | None = None
    for starts, ends in sorted(intervals):
        if current is None or starts > current[1]:
            if current is not None:
                total += int((current[1] - current[0]).total_seconds())
            current = [starts, ends]
        elif ends > current[1]:
            current[1] = ends
    if current is not None:
        total += int((current[1] - current[0]).total_seconds())
    return total


def registered_customer_row(
    store: Store, code: str, registered_at: str = "2024-01-01T09:00:00Z"
) -> int:
    customer_id = insert_customer(store, code)
    store.connection.execute(
        "UPDATE customers SET created_at = ? WHERE id = ?",
        (registered_at, customer_id),
    )
    return customer_id


def blocked_customer_row(store: Store, code: str, *, blocked: int = 0) -> int:
    cursor = store.connection.execute(
        "INSERT INTO customers(code, name, contact, blocked, created_at) VALUES (?, ?, ?, ?, ?)",
        (code, f"Customer {code}", f"{code.lower()}@example.test", blocked, CREATED),
    )
    return int(cursor.lastrowid or 0)


def photo_marker_row(store: Store, asset_id: int, detail: Any) -> None:
    store.audit(
        "sam",
        photos.REGISTERED_ACTION,
        "asset",
        asset_id,
        detail if isinstance(detail, str) else json.dumps(detail),
    )


def profitability_rollup(entries: Any, key: str) -> list[dict[str, Any]]:
    def pct(part: int, total: int) -> float | None:
        return None if total <= 0 else round_half_away(Fraction(part * 10000, total)) / 100

    groups: dict[Any, list[Any]] = {}
    for entry in entries:
        groups.setdefault(entry[key], []).append(entry)
    rows = [
        {
            key: name,
            "rental_count": len(members),
            "loss_making_count": sum(x["band"] == "loss_making" for x in members),
            "net_revenue_cents": sum(x["net_revenue_cents"] for x in members),
            "direct_costs_cents": sum(x["direct_costs_cents"] for x in members),
            "profit_cents": sum(x["profit_cents"] for x in members),
            "margin_percent": pct(
                sum(x["profit_cents"] for x in members),
                sum(x["net_revenue_cents"] for x in members),
            ),
            "outstanding_cents": sum(x["outstanding_cents"] for x in members),
        }
        for name, members in groups.items()
    ]
    return sorted(rows, key=lambda row: (-row["profit_cents"], str(row[key])))


FLEET = (GENERATOR_CLI_ASSET, DRILL_CLI_ASSET)
OUT_S, BACK_S = "2026-02-02T09:00:00Z", "2026-02-04T09:00:00Z"


def february_ledger(db: str, capsys: Capsys) -> None:
    """Two February hires and one completed maintenance order.

    CUST-1 hires the generator for two days at 100.00 a day, returns
    it with 20.00 damage and 5.00 cleaning, pays 125.00 of the
    225.00 billed and gets 200.00 of the 500.00 deposit back, so
    100.00 is still owed and 300.00 of custody is still held.
    CUST-2 hires the drill for one day at 40.00 and settles in full.
    Completed maintenance starting in February costs 75.00.
    """
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")

    _, rental_one = hire_february_cli(db, capsys, "GEN-1", "500.00")
    return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-02-04T09:00:00Z",
        damage="20.00",
        cleaning="5.00",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_one), "125.00", "card")
    refund_deposit_cli(db, capsys, str(rental_one), "200.00")

    _, rental_two = hire_february_cli(
        db, capsys, "DRILL-1", "200.00", customer_code="CUST-2", ends_at="2026-02-03T09:00:00Z"
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-02-03T09:00:00Z")
    settle_rental_cli(db, capsys, "CUST-2", str(rental_two), "40.00", "card", "200.00")

    code, order = schedule_maintenance_cli(
        db,
        capsys,
        "GEN-1",
        kind="service",
        starts_at="2026-02-10T09:00:00Z",
        ends_at="2026-02-11T09:00:00Z",
    )
    assert code == 0, order
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", "75.00")


def shared_ledger_cli(db: str, capsys: Capsys, *, writeoff: bool = False) -> None:
    """Two December hires billing 350.00 gross, 10.00 credits, 340.00 net.

    CUST-1 hires the whole kit (generator 100.00 and drill 40.00 a
    day) for two days: rental 280.00, damage 20.00, cleaning 10.00
    and a 10.00 goodwill credit net to 300.00. They pay 240.00 and
    get 650.00 of the 700.00 deposit back, so 60.00 is owed against
    50.00 of custody still held; with ``writeoff`` another 10.00 is
    written off first, leaving 50.00 owed. CUST-2 hires the drill
    alone for one day at 40.00, overpays with 70.00 and gets the
    200.00 deposit back whole, leaving 30.00 of wallet credit.
    """
    seed_cli(db, capsys, assets=FLEET)
    add_customer_cli(db, capsys, "CUST-2", "Beta Sites")
    cli_ok(
        db,
        capsys,
        "kit",
        "create",
        "--code",
        "KIT-1",
        "--name",
        "Site kit",
        "--asset",
        "GEN-1",
        "--asset",
        "DRILL-1",
    )

    _, rental_one = hire_cli(
        db,
        capsys,
        "CUST-1",
        "2026-12-02T09:00:00Z",
        "2026-12-04T09:00:00Z",
        "GEN-1",
        "DRILL-1",
        deposit="700.00",
    )
    return_rental_cli(
        db,
        capsys,
        str(rental_one),
        at="2026-12-04T09:00:00Z",
        damage="20.00",
        cleaning="10.00",
    )
    if writeoff:
        # Returns queue turnaround; ready before DRILL-1 is hired again.
        turnaround_ready_cli(db, capsys, "DRILL-1", at="2026-12-04T09:00:00Z")
    cli_ok(
        db,
        capsys,
        "rental",
        "charge",
        str(rental_one),
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-10.00",
        "--note",
        "Goodwill: late delivery by us",
    )
    pay_rental_cli(db, capsys, "CUST-1", str(rental_one), "240.00", "card")
    if writeoff:
        cli_ok(
            db,
            capsys,
            "rental",
            "pay",
            "--customer",
            "CUST-1",
            "--amount",
            "10.00",
            "--kind",
            "writeoff",
            "--rental",
            str(rental_one),
            "--note",
            "Uncollectable, agreed by manager",
        )
    refund_deposit_cli(db, capsys, str(rental_one), "650.00")
    # Returned kit sits in turnaround until marked ready; the drill's
    # next hire cannot confirm or check out before that (README). In
    # the writeoff story DRILL-1 was already marked ready above.
    if not writeoff:
        turnaround_ready_cli(db, capsys, "DRILL-1", at="2026-12-04T10:00:00Z")
    turnaround_ready_cli(db, capsys, "GEN-1", at="2026-12-04T10:00:00Z")
    owed = 5_000 if writeoff else 6_000
    assert customer_balance_cli(db, capsys, "CUST-1")["balance_cents"] == owed

    _, rental_two = hire_cli(
        db,
        capsys,
        "CUST-2",
        "2026-12-07T09:00:00Z",
        "2026-12-08T09:00:00Z",
        "DRILL-1",
        deposit="200.00",
    )
    return_rental_cli(db, capsys, str(rental_two), at="2026-12-08T09:00:00Z")
    pay_rental_cli(db, capsys, "CUST-2", str(rental_two), "70.00", "card")
    refund_deposit_cli(db, capsys, str(rental_two), "200.00")
    assert customer_balance_cli(db, capsys, "CUST-2")["balance_cents"] == -3_000


def customer_rental_row(
    store: Store,
    customer_id: int,
    checked_out_at: str,
    returned_at: str | None,
    charge_cents: int,
    *,
    kind: str = "rental",
    charge_created_at: str | None = None,
) -> int:
    ends_at = returned_at or "2026-07-08T09:00:00Z"
    charges = [(kind, charge_cents, charge_created_at or checked_out_at)] if charge_cents else []
    return fulfilled_rental_row(
        store,
        customer_id,
        starts_at=checked_out_at,
        ends_at=ends_at,
        quoted_cents=charge_cents,
        reservation_created_at=checked_out_at,
        checked_out_at=checked_out_at,
        due_at=ends_at,
        returned_at=returned_at,
        rental_created_at=checked_out_at,
        charges=charges,
    )[1]


def rental_charge_row(
    store: Store,
    customer_id: int,
    *,
    due_at: str,
    charge_cents: int,
    deposit_held_cents: int = 0,
) -> int:
    # The charge is recorded the day it happened (checkout), never
    # after the due date: aging counts from the later of the two, so
    # a charge stamped CREATED would shrink an old debt's age.
    return fulfilled_rental_row(
        store,
        customer_id,
        starts_at="2025-01-01T00:00:00Z",
        ends_at=due_at,
        quoted_cents=charge_cents,
        reservation_created_at=CREATED,
        checked_out_at="2025-01-01T00:00:00Z",
        due_at=due_at,
        returned_at=None,
        status="returned",
        deposit_held_cents=deposit_held_cents,
        rental_created_at=CREATED,
        charges=[("rental", charge_cents, "2025-01-01T00:00:00Z")],
    )[1]


def photo_rental_row(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    *,
    status: str = "returned",
    returned_at: str | None = "2026-02-04T09:00:00Z",
) -> int:
    reservation_id = insert_reservation(
        store,
        customer_id,
        [(asset_id, 10_000) for asset_id in asset_ids],
        starts_at="2026-02-02T09:00:00Z",
        ends_at="2026-02-04T09:00:00Z",
        quoted_cents=20_000,
    )
    return rental_row(
        store,
        reservation_id,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-04T09:00:00Z",
        returned_at=returned_at,
        status=status,
        created_at="2026-02-02T09:00:00Z",
    )


def depot_rental_row(
    store: Store,
    reservation_id: int,
    *,
    due_days: float,
    returned_days: float | None,
) -> int:
    status = "returned" if returned_days is not None else "out"
    returned = stamp(START + timedelta(days=returned_days)) if returned_days else None
    return rental_row(
        store,
        reservation_id,
        checked_out_at=stamp(START),
        due_at=stamp(START + timedelta(days=due_days)),
        returned_at=returned,
        status=status,
        created_at=stamp(START),
    )


def forecast_reservation_row(
    store: Store,
    customer_id: int,
    asset_ids: list[int],
    starts_at: str,
    ends_at: str,
    *,
    status: str = "confirmed",
) -> None:
    reservation_row(
        store,
        customer_id,
        asset_ids,
        created_at="2026-01-01T00:00:00Z",
        starts_at=starts_at,
        ends_at=ends_at,
        status=status,
        quoted_cents=0,
    )


def staffing_rental_row(
    store: Store,
    reservation_id: int,
    *,
    checkout_days: float,
    due_days: float,
    returned_days: float | None,
) -> int:
    return rental_row(
        store,
        reservation_id,
        checked_out_at=stamp(START + timedelta(days=checkout_days)),
        due_at=stamp(START + timedelta(days=due_days)),
        returned_at=(
            stamp(START + timedelta(days=returned_days)) if returned_days is not None else None
        ),
        status="returned" if returned_days is not None else "out",
        created_at=stamp(START + timedelta(days=checkout_days)),
    )


def kit_reservation_row(
    store: Store,
    reservation_id: int,
    asset_id: int,
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
) -> None:
    with store.transaction():
        reservation_row(
            store,
            1,
            [asset_id],
            created_at=CREATED,
            starts_at=stamp(starts),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=0,
            reservation_id=reservation_id,
        )


def complete_maintenance_order(
    db: str,
    capsys: Capsys,
    asset_code: str,
    *,
    kind: str,
    starts_at: str,
    ends_at: str,
    cost: str,
) -> None:
    status, order = schedule_maintenance_cli(
        db, capsys, asset_code, kind=kind, starts_at=starts_at, ends_at=ends_at, cost=cost
    )
    assert status == 0, order
    cli_ok(db, capsys, "maintenance", "start", str(order["id"]))
    done = cli_ok(db, capsys, "maintenance", "complete", str(order["id"]), "--cost", cost)
    assert done["status"] == "done"


def hire_and_settle_cli(
    db: str,
    capsys: Capsys,
    starts_at: str,
    ends_at: str,
    *asset_codes: str,
    deposit: str,
    amount: str,
) -> None:
    _, rental_id = hire_cli(db, capsys, "CUST-1", starts_at, ends_at, *asset_codes, deposit=deposit)
    return_rental_cli(db, capsys, str(rental_id), at=ends_at)
    # A return queues turnaround; the shop marks it ready before the
    # next hire of the same asset can check out.
    for code in asset_codes:
        turnaround_ready_cli(db, capsys, code, at=ends_at)
    settle_rental_cli(db, capsys, "CUST-1", str(rental_id), amount, "card", deposit)


def margin_rental_row(store: Store, rental_id: int, customer_id: int, asset_ids: list[int]) -> None:
    insert_returned_rental(
        store,
        rental_id,
        customer_id,
        asset_ids,
        checked_out_at="2026-02-02T09:00:00Z",
        due_at="2026-02-09T09:00:00Z",
        deposit_held_cents=0,
    )


def maintenance_order_row(
    store: Store,
    asset_id: int,
    starts_at: str,
    ends_at: str,
    *,
    status: str = "done",
    cost_cents: int = 0,
) -> None:
    order_row(
        store, asset_id, "repair", starts_at, ends_at, status, cost_cents, created_at=starts_at
    )


asset_row = make_asset


def payment_row(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    created_at: str,
    note: str = "",
    *,
    method: str = "",
) -> None:
    """One raw payment row at an exact instant."""
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, method, "
        "note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (customer_id, rental_id, kind, amount_cents, method, note, created_at),
    )


def order_row(
    store: Store,
    asset_id: int,
    kind: str,
    starts_at: str,
    ends_at: str,
    status: str,
    cost_cents: int = 0,
    *,
    created_at: str,
) -> int:
    """One raw maintenance order row with an exact kind, cost and status."""
    cursor = store.connection.execute(
        "INSERT INTO maintenance_orders(asset_id, kind, starts_at, ends_at, status, "
        "cost_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (asset_id, kind, starts_at, ends_at, status, cost_cents, created_at),
    )
    return int(cursor.lastrowid or 0)


def service_plan_row(
    store: Store,
    asset_id: int,
    name: str,
    *,
    interval_days: int,
    last_done_at: str,
    created_at: str,
    active: int = 1,
    interval_meter: int | None = None,
    last_meter: int = 0,
) -> int:
    """One raw service plan row."""
    cursor = store.connection.execute(
        "INSERT INTO service_plans(asset_id, name, interval_days, interval_meter, "
        "last_done_at, last_meter, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            asset_id,
            name,
            interval_days,
            interval_meter,
            last_done_at,
            last_meter,
            active,
            created_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def insert_audit_row(
    store: Store,
    action: str,
    detail: object,
    created_at: str,
    *,
    entity: str = "asset",
    entity_id: int | str | None = 1,
    actor: str = "sam",
) -> int:
    """One audit_log row exactly as written, for timeline-style suites."""
    text = detail if isinstance(detail, str) else json.dumps(detail, sort_keys=True)
    cursor = store.connection.execute(
        "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (actor, action, entity, entity_id, text, created_at),
    )
    return int(cursor.lastrowid or 0)


def audit_row(
    store: Store,
    action: str,
    entity: str,
    entity_id: int | str | None,
    detail: str,
    created_at: str,
    *,
    actor: str = "tester",
) -> int:
    """One raw audit row at an exact instant."""
    return insert_audit_row(
        store, action, detail, created_at, entity=entity, entity_id=entity_id, actor=actor
    )


def reservation_row(
    store: Store,
    customer_id: int,
    lines: list[int],
    *,
    created_at: str,
    starts_at: str,
    ends_at: str,
    status: str,
    quoted_cents: int,
    deposit_cents: int = 0,
    line_deposit_cents: int = 50000,
    confirmed_audit: bool = False,
    reservation_id: int | None = None,
) -> int:
    """One raw reservation with a 100.00/day line per asset."""
    cursor = store.connection.execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, "
        "quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            reservation_id,
            customer_id,
            starts_at,
            ends_at,
            status,
            quoted_cents,
            deposit_cents,
            created_at,
        ),
    )
    reservation_id = int(cursor.lastrowid or 0)
    for asset_id in lines:
        store.connection.execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, "
            "daily_rate_cents, deposit_cents) VALUES (?, ?, 10000, ?)",
            (reservation_id, asset_id, line_deposit_cents),
        )
    return reservation_id


def clear_env(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Keep a developer's Kitward environment out of a contract test."""
    for name in names:
        monkeypatch.delenv(name, raising=False)


def document_world(
    store: Store, assets: dict[str, tuple[str, str, str, str]], empty_category: str
) -> dict[str, int]:
    """Depots NORTH/SOUTH/EAST(inactive), four categories, named assets."""
    ids: dict[str, int] = {}
    with store.transaction():
        depots = {
            code: insert_depot(store, code, active=0 if code == "EAST" else 1)
            for code in ("NORTH", "SOUTH", "EAST")
        }
        cats = {
            code: insert_category(store, code) for code in ("POWER", "TOOL", "LIFT", empty_category)
        }
        for code, (name, depot, category, status) in assets.items():
            ids[code] = insert_asset(
                store, code, depots[depot], cats[category], name=name, status=status
            )
    return ids


def rate_world(
    store: Store,
    customers: dict[str, int],
    assets: dict[str, tuple[str, int, int, str]],
) -> Store:
    """One depot, three categories, blocked-flagged customers, rated assets."""
    depot = insert_depot(store, "NORTH")
    cats = {code: insert_category(store, code) for code in ("POWER", "TOOL", "EMPTYCAT")}
    for code, blocked in customers.items():
        insert_customer(store, code, blocked=blocked)
    for code, (category, rate, deposit, status) in assets.items():
        insert_asset(
            store,
            code,
            depot,
            cats[category],
            daily_rate_cents=rate,
            deposit_cents=deposit,
            status=status,
        )
    store.connection.commit()
    return store


def rental_row(
    store: Store,
    reservation_id: int,
    *,
    checked_out_at: str,
    due_at: str,
    returned_at: str | None,
    status: str | None = None,
    deposit_held_cents: int = 0,
    created_at: str | None = None,
    rental_id: int | None = None,
) -> int:
    """One raw rental row; status follows returned_at unless named."""
    cursor = store.connection.execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, "
        "status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            rental_id,
            reservation_id,
            checked_out_at,
            due_at,
            returned_at,
            status or ("returned" if returned_at else "out"),
            deposit_held_cents,
            created_at or checked_out_at,
        ),
    )
    return int(cursor.lastrowid or 0)


def fulfilled_rental_row(
    store: Store,
    customer_id: int,
    *,
    starts_at: str,
    ends_at: str,
    quoted_cents: int = 0,
    deposit_cents: int = 0,
    reservation_created_at: str,
    checked_out_at: str,
    due_at: str,
    returned_at: str | None,
    status: str | None = None,
    deposit_held_cents: int = 0,
    rental_created_at: str,
    charges: Sequence[tuple[str, int, str]] = (),
    reservation_status: str = "fulfilled",
    reservation_id: int | None = None,
    rental_id: int | None = None,
    asset_ids: Sequence[int] = (),
    line_deposit_cents: int = 50000,
) -> tuple[int, int]:
    """A fulfilled reservation, its lines, rental and charges; both ids back."""
    reservation = reservation_row(
        store,
        customer_id,
        list(asset_ids),
        created_at=reservation_created_at,
        starts_at=starts_at,
        ends_at=ends_at,
        status=reservation_status,
        quoted_cents=quoted_cents,
        deposit_cents=deposit_cents,
        line_deposit_cents=line_deposit_cents,
        reservation_id=reservation_id,
    )
    rental = rental_row(
        store,
        reservation,
        checked_out_at=checked_out_at,
        due_at=due_at,
        returned_at=returned_at,
        status=status,
        deposit_held_cents=deposit_held_cents,
        created_at=rental_created_at,
        rental_id=rental_id,
    )
    for kind, amount, created_at in charges:
        charge_row(store, rental, kind, amount, created_at)
    return reservation, rental


def returned_rental_world(
    store: Store, *, deposit_held_cents: int, other_customer: bool = False
) -> dict[str, int]:
    """One returned rental (id 1) for CUST-1 with the given deposit held."""
    depot_id = insert_depot(store, "NORTH")
    category_id = insert_category(store, "POWER")
    asset_id = insert_asset(store, "GEN-1", depot_id, category_id)
    customer_id = insert_customer(store, "CUST-1")
    other_id = insert_customer(store, "CUST-2") if other_customer else None
    insert_returned_rental(
        store,
        1,
        customer_id,
        [asset_id],
        checked_out_at=stamp(at()),
        due_at=stamp(at(days=2)),
        deposit_held_cents=deposit_held_cents,
    )
    world = {"customer_id": customer_id, "rental_id": 1}
    if other_id is not None:
        world["other_id"] = other_id
    return world


def bare_rental_row(store: Store, customer_id: int, instant: str, *, commit: bool = False) -> int:
    """One fulfilled reservation and rental at one instant, no lines."""
    reservation_id = reservation_row(
        store,
        customer_id,
        [],
        created_at=instant,
        starts_at=instant,
        ends_at="2027-01-01T09:00:00Z",
        status="fulfilled",
        quoted_cents=0,
    )
    rental_id = rental_row(
        store, reservation_id, checked_out_at=instant, due_at=instant, returned_at=instant
    )
    if commit:
        store.connection.commit()
    return rental_id


def instant_charge_row(
    store: Store,
    rental_id: int,
    kind: str,
    cents: int,
    instant: str,
    *,
    commit: bool = False,
    note: bool = True,
) -> None:
    """One raw charge row stamped at an exact instant."""
    charge_row(store, rental_id, kind, cents, instant)
    if commit:
        store.connection.commit()


def half_up_fraction(value: Fraction) -> int:
    """A non-negative fraction rounded half up to a whole number."""
    return int(value + Fraction(1, 2))


def depreciation_amounts(cost: int, method: str, life: int, salvage_percent: int) -> list[int]:
    """Monthly depreciation amounts landing exactly on salvage.

    Straight line by cumulative rounding; double-declining balance
    switching to straight line over the remaining periods.
    """
    periods = life * 12
    base = cost - half_up_fraction(Fraction(cost * salvage_percent, 100))
    if method == "straight_line":
        targets = [
            half_up_fraction(Fraction(base * index, periods)) for index in range(periods + 1)
        ]
        return [targets[index + 1] - targets[index] for index in range(periods)]
    amounts, book, remaining = [], cost, base
    for index in range(periods):
        amount = min(
            remaining,
            max(
                half_up_fraction(Fraction(2 * book, periods)),
                half_up_fraction(Fraction(remaining, periods - index)),
            ),
        )
        amounts.append(amount)
        book -= amount
        remaining -= amount
    return amounts


def depreciation_valuation(
    cost: int,
    in_service: datetime,
    method: str,
    life: int,
    salvage_percent: int,
    as_of: datetime,
) -> dict[str, Any]:
    """Headline depreciation figures plus the full period list."""
    salvage = half_up_fraction(Fraction(cost * salvage_percent, 100))
    base = cost - salvage
    figures = depreciation_amounts(cost, method, life, salvage_percent)
    periods, accumulated, elapsed_count = [], 0, 0
    for index, amount in enumerate(figures):
        starts = add_months(in_service, index)
        ends = add_months(in_service, index + 1)
        accumulated += amount
        elapsed = ends <= as_of
        elapsed_count += elapsed
        periods.append(
            {
                "period": index + 1,
                "starts_at": stamp_utc(starts),
                "ends_at": stamp_utc(ends),
                "amount_cents": amount,
                "accumulated_cents": accumulated,
                "book_value_cents": cost - accumulated,
                "elapsed": elapsed,
            }
        )
    to_date = sum(figures[:elapsed_count])
    return {
        "cost_cents": cost,
        "salvage_cents": salvage,
        "depreciable_base_cents": base,
        "periods_total": life * 12,
        "periods_elapsed": elapsed_count,
        "accumulated_cents": to_date,
        "book_value_cents": cost - to_date,
        "fully_depreciated": to_date >= base,
        "periods": periods,
    }


def median_of(values: Sequence[Any]) -> Fraction | None:
    """Exact median as a fraction; None when there is nothing to take."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return Fraction(ordered[middle])
    return (Fraction(ordered[middle - 1]) + Fraction(ordered[middle])) / 2


def tables_snapshot(
    store: Store, *tables: str, order: str = "id"
) -> tuple[list[dict[str, Any]], ...]:
    """Every row of the named tables, in order, for refusal proofs."""
    return tuple(
        store.fetch_all(f"SELECT * FROM {table} ORDER BY {order}")  # noqa: S608
        for table in tables
    )


def cleaned_label(text: str) -> str:
    """The flattening model: non-printables to spaces, runs collapsed."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def rounded_fraction(value: Fraction) -> float:
    """Exact fraction as a float rounded half-up to two places."""
    quotient = Decimal(value.numerator) / Decimal(value.denominator)
    return float(quotient.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def assert_refusals(error: type[Exception], *cases: tuple[str, Callable[[], object]]) -> None:
    """Each call refused with its named code, in order."""
    for code, call in cases:
        with raises_code(error, code):
            call()


def assert_validation_refusals(*cases: tuple[str, Callable[[], object]]) -> None:
    """Each call refused with its named validation code, in order."""
    assert_refusals(ValidationError, *cases)


def depot_small_store(
    path: Path, spec: Sequence[tuple[str, int | None] | tuple[str, int | None, int]]
) -> Store:
    """One depot per spec entry; a charge makes its single asset rented.

    Entries are (depot code, charge cents or None for an empty depot)
    with an optional maintenance cost. A zero charge writes no charge
    row. The hire runs 2026-02-02 to 2026-02-03 at 09:00 UTC.
    """
    opened = Store.open(path)
    category = insert_category(opened, "POWER")
    customer = insert_customer(opened, "CUST-1")
    with opened.transaction():
        for entry in spec:
            code, charge = entry[0], entry[1]
            maintenance = entry[2] if len(entry) > 2 else 0
            depot = insert_depot(opened, code, name=f"{code.title()} depot")
            if charge is None:
                continue
            asset = insert_asset(opened, f"{code}-1", depot, category)
            reservation_id = reservation_row(
                opened,
                customer,
                [asset],
                created_at=stamp(md_h(2, 2)),
                starts_at=stamp(md_h(2, 2)),
                ends_at=stamp(md_h(2, 3)),
                status="confirmed",
                quoted_cents=0,
                line_deposit_cents=0,
            )
            rental_id = rental_row(
                opened,
                reservation_id,
                checked_out_at=stamp(md_h(2, 2)),
                due_at=stamp(md_h(2, 3)),
                returned_at=stamp(md_h(2, 3)),
            )
            if charge:
                charge_row(opened, rental_id, "rental", charge, stamp(md_h(2, 2)))
            if maintenance:
                order_row(
                    opened,
                    asset,
                    "service",
                    stamp(md_h(2, 2)),
                    stamp(md_h(2, 3)),
                    "done",
                    maintenance,
                    created_at=stamp(md_h(2, 2)),
                )
    return opened


def seed_depot_survey_world(
    store: Store,
    depots: Sequence[tuple[str, int]],
    assets: Sequence[tuple[Any, ...]],
    reservations: Sequence[tuple[Any, ...]],
    maintenance: Sequence[tuple[Any, ...]],
    *,
    transfers: Sequence[tuple[Any, ...]] = (),
    deliveries: Sequence[tuple[Any, ...]] = (),
    junk_survey_audit: bool = False,
) -> Store:
    """Seed the depot survey world the benchmark/efficiency models mirror.

    Assets are (code, depot index, status[, replacement cents]);
    reservations are (lines, starts, ends, status, due, returned,
    charges, survey) with charges (cents, created) and survey
    (score, at) or None; maintenance is (asset, starts, status, cost);
    transfers (asset, from, to, starts, status); deliveries
    (reservation index, status, completed).
    """
    from kitward import customer_surveys

    depot_ids = [
        insert_depot(store, code, name=f"{code.title()} depot", active=active)
        for code, active in depots
    ]
    category = insert_category(store, "POWER")
    customer = insert_customer(store, "CUST-1")
    asset_ids = [
        insert_asset(
            store,
            row[0],
            depot_ids[row[1]],
            category,
            status=row[2],
            **({"replacement_cents": row[3]} if len(row) > 3 else {}),
        )
        for row in assets
    ]
    surveys: list[tuple[int, Any]] = []
    rentals: list[int] = []
    with store.transaction():
        execute = store.connection.execute
        for lines, starts, ends, status, due, returned, charges, survey in reservations:
            _, rental_id = fulfilled_rental_row(
                store,
                customer,
                starts_at=stamp(starts),
                ends_at=stamp(ends),
                reservation_created_at=stamp(starts),
                checked_out_at=stamp(starts),
                due_at=stamp(due),
                returned_at=stamp(returned) if returned else None,
                status="returned" if returned else "out",
                rental_created_at=stamp(starts),
                reservation_status=status,
                asset_ids=[asset_ids[line] for line in lines],
                line_deposit_cents=0,
                charges=[("rental", amount, stamp(created)) for amount, created in charges],
            )
            rentals.append(rental_id)
            if survey:
                surveys.append((rental_id, survey))
        for asset, starts, status, cost in maintenance:
            order_row(
                store,
                asset_ids[asset],
                "service",
                stamp(starts),
                stamp(starts + timedelta(days=1)),
                status,
                cost,
                created_at=stamp(starts),
            )
        for asset, source, target, starts, status in transfers:
            execute(
                "INSERT INTO transfers(asset_id, from_depot_id, to_depot_id, "
                "starts_at, ends_at, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    asset_ids[asset],
                    depot_ids[source],
                    depot_ids[target],
                    stamp(starts),
                    stamp(starts + timedelta(days=1)),
                    status,
                    stamp(starts),
                ),
            )
        for index, status, completed in deliveries:
            execute(
                "INSERT INTO deliveries(rental_id, kind, address, scheduled_at, "
                "status, fee_cents, created_at, completed_at) "
                "VALUES (?, 'delivery', 'Site', ?, ?, 0, ?, ?)",
                (
                    rentals[index],
                    stamp(reservations[index][1]),
                    status,
                    stamp(reservations[index][1]),
                    stamp(completed) if completed else None,
                ),
            )
        if junk_survey_audit:
            audit_row(
                store,
                customer_surveys.RECORDED_ACTION,
                "rental",
                999999,
                "not json",
                stamp(md_h(2, 2)),
            )
    for rental_id, (score, when) in surveys:
        customer_surveys.record_survey(store, "tester", rental_id, score, at=when)
    return store


def seed_depot_cli_hires(
    db: str,
    capsys: Capsys,
    extra: Callable[[Any], None] | None = None,
) -> Store:
    """The CLI shop plus EAST/GEN-1 and three cross-depot hires.

    Hires: January 100.00 on asset 1, February 300.01 on assets 1-2,
    February -20.00 on asset 2. ``extra`` runs inside the same
    transaction with the connection's execute, for maintenance or
    write-off rows a report also reads. Returns the opened store.
    """
    seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        "GEN-1",
        "--name",
        "Generator",
        "--category",
        "TOOLS",
        "--depot",
        "EAST",
        "--daily-rate",
        "100.00",
        "--deposit",
        "500.00",
        "--replacement",
        "9000.00",
    )
    opened = Store.open(db)
    hires = (
        (1, md_h(1, 10), md_h(1, 12), 10000, (1,)),
        (2, md_h(2, 10), md_h(2, 13), 30001, (1, 2)),
        (3, md_h(2, 15), md_h(2, 16), -2000, (2,)),
    )
    with opened.transaction():
        execute = opened.connection.execute
        for rid, out, due, amount, asset_ids in hires:
            fulfilled_rental_row(
                opened,
                1,
                starts_at=stamp(out),
                ends_at=stamp(due),
                reservation_created_at=stamp(out),
                checked_out_at=stamp(out),
                due_at=stamp(due),
                returned_at=stamp(due),
                status="returned",
                rental_created_at=stamp(out),
                reservation_id=rid,
                rental_id=rid,
                asset_ids=list(asset_ids),
                line_deposit_cents=0,
                charges=[("rental", amount, stamp(out))],
            )
        if extra is not None:
            extra(execute)
    return opened


def assert_single_asset_cli_law(
    db: str,
    capsys: Capsys,
    command: str,
    band: str,
    *,
    count_in_totals: bool,
    report_args: Sequence[str],
    bad_args: Sequence[str],
    rows_rank: bool = False,
) -> None:
    """One seeded GEN-1 through a report, its rows, and its refusals."""
    seed_cli(
        db,
        capsys,
        category=("POWER", "Power"),
        assets=(("GEN-1", "Generator", "100.00", "500.00", "1000.00"),),
    )
    code, payload = run_cli_json(db, capsys, "report", command, *report_args)
    count = payload["totals"]["asset_count"] if count_in_totals else payload["asset_count"]
    assert code == 0 and count == 1
    assert payload["assets"][0]["asset_code"] == "GEN-1"
    assert payload["assets"][0]["band"] == band
    code, rows = run_cli_json(
        db, capsys, "report", f"{command}-rows", "--depot", "MAIN", "--limit", "1"
    )
    assert code == 0 and rows[0]["asset_code"] == "GEN-1"
    if rows_rank:
        assert rows[0]["rank"] == 1
    code, payload = run_cli_json(db, capsys, "report", command, "--depot", "EAST")
    assert code == 1 and payload["error"] == "depot_not_found"
    code, payload = run_cli_json(db, capsys, "report", command, *bad_args)
    assert code == 2 and payload["error"] == "bad_int"


def assert_depot_cli_law(
    tmp_path: Path,
    capsys: Capsys,
    report: Callable[..., dict[str, Any]],
    rows: Callable[..., Any],
    command: str,
) -> None:
    """The depot report CLI answers exactly the library report.

    Seeds the CLI shop, adds EAST with GEN-1, hires assets 1-2 over
    2026-02-02..04 with a 300.01 charge, then checks the report, its
    one-row form, bad limits, a reversed window and a junk instant.
    """
    db = str(tmp_path / "kitward.db")
    seed_cli(db, capsys)
    cli_ok(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot")
    cli_ok(
        db,
        capsys,
        "asset",
        "add",
        "--code",
        "GEN-1",
        "--name",
        "Generator",
        "--category",
        "TOOLS",
        "--depot",
        "EAST",
        "--daily-rate",
        "100.00",
        "--deposit",
        "500.00",
        "--replacement",
        "9000.00",
    )
    opened = Store.open(db)
    with opened.transaction():
        reservation_id = reservation_row(
            opened,
            1,
            [1, 2],
            created_at=stamp(md_h(2, 2)),
            starts_at=stamp(md_h(2, 2)),
            ends_at=stamp(md_h(2, 4)),
            status="confirmed",
            quoted_cents=0,
            line_deposit_cents=0,
        )
        rental_id = rental_row(
            opened,
            reservation_id,
            checked_out_at=stamp(md_h(2, 2)),
            due_at=stamp(md_h(2, 4)),
            returned_at=stamp(md_h(2, 5)),
        )
        charge_row(opened, rental_id, "rental", 30001, stamp(md_h(2, 2)))
    expected = report(opened, md_h(2, 2), md_h(2, 9))
    opened.close()
    args = ("report", command, "--from", stamp(md_h(2, 2)), "--to", stamp(md_h(2, 9)))
    code, payload = run_cli_json(db, capsys, *args)
    assert (code, payload) == (0, expected)
    code, payload = run_cli_json(
        db,
        capsys,
        "report",
        f"{command}-rows",
        "--from",
        "2026-02-02T11:00:00+02:00",
        "--to",
        stamp(md_h(2, 9)),
        "--limit",
        "1",
    )
    assert code == 0 and payload == rows({**expected, "depots": expected["depots"][:1]})
    for extra in (("--limit", "0"), ("--limit", "1001")):
        code, payload = run_cli_json(db, capsys, *args, *extra)
        assert code == 2 and payload["error"] == "bad_int"
    code, payload = run_cli_json(
        db, capsys, "report", command, "--from", stamp(md_h(2, 9)), "--to", stamp(md_h(2, 2))
    )
    assert code == 2 and payload["error"] == "bad_window"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", command, "--from", "junk", "--to", stamp(md_h(2, 9)))
    assert caught.value.code == 2


def inspection_row(
    store: Store, asset_id: int, result: str, created_at: str, *, damage_cents: int = 0
) -> None:
    store.connection.execute(
        "INSERT INTO inspections(asset_id, result, damage_cents, created_at) VALUES (?, ?, ?, ?)",
        (asset_id, result, damage_cents, created_at),
    )


def parse_instant(text: str) -> datetime:
    """An aware ISO instant (Z or offset spelling) read in UTC."""
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError(f"naive instant: {text!r}")
    return moment.astimezone(UTC)


# Statement kinds: charges up, settlements down, custody never moves it.
STATEMENT_CHARGE_KINDS = frozenset({"rental", "late", "damage", "cleaning", "delivery", "other"})
STATEMENT_SETTLEMENT_KINDS = frozenset({"payment", "refund", "writeoff"})


def _statement_line_sum(statement: dict[str, Any], kinds: frozenset[str], field: str) -> int:
    """Sum one money field over the statement lines of the given kinds."""
    return sum(int(line[field]) for line in statement["lines"] if line["kind"] in kinds)


def statement_charge_cents(statement: dict[str, Any]) -> int:
    """Sum of a statement's charge lines."""
    return _statement_line_sum(statement, STATEMENT_CHARGE_KINDS, "amount_cents")


def statement_settlement_effect_cents(statement: dict[str, Any]) -> int:
    """Sum of a statement's settlement balance effects (negative)."""
    return _statement_line_sum(statement, STATEMENT_SETTLEMENT_KINDS, "balance_effect_cents")


def charges_by_kind(charges: Sequence[dict[str, Any]]) -> dict[str, int]:
    """Charge totals grouped by kind, for exact statement assertions."""
    by_kind: dict[str, int] = {}
    for charge in charges:
        kind = str(charge["kind"])
        by_kind[kind] = by_kind.get(kind, 0) + int(charge["amount_cents"])
    return by_kind


# fmt: off
def by_code(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Report entries indexed by their code field, for exact assertions."""
    return {str(row[key]): row for row in rows}
def report_by_code(
    report: dict[str, Any], section: str, key: str
) -> dict[str, dict[str, Any]]:
    """One report section indexed by its code field, for exact assertions."""
    return by_code(report[section], key)

class OffsetlessTz(tzinfo):
    """A tzinfo that reports no offset: naive in effect, must be refused."""
    def utcoffset(self, dt: datetime | None) -> None:
        return None
class BrokenTz(tzinfo):
    """A tzinfo whose offset lookup raises: must be refused typed."""
    def utcoffset(self, dt: datetime | None) -> timedelta:
        raise RuntimeError("broken")
class WideTz(tzinfo):
    """A tzinfo reporting a full day's offset: must be refused typed."""
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=24)
class TextOffsetTz(tzinfo):
    """A tzinfo reporting text instead of an offset: must be refused typed."""
    def utcoffset(self, dt: datetime | None) -> timedelta:
        return "UTC"  # type: ignore[return-value]
def assert_trend_validation(report: Callable[..., dict[str, Any]], store: Store,
    start: str, end: str, *, filters: dict[str, str] | None = None,
    option: tuple[str, Sequence[Any]] | None = None,
    blank: dict[str, str] | None = None, broken_tz: bool = False,
    microsecond: bool = False) -> None:
    """The window/time/limit refusals every monthly trend report shares.

    ``filters`` names filter values refused ``<entity>_not_found`` as
    given, ``option`` an option and its ``bad_int`` values, ``blank`` a
    blank filter refused ``blank``; ``broken_tz``/``microsecond`` add
    those ``bad_time`` starts. Every condition stays the caller's.
    """
    for args, code in (((end, start), "bad_window"), ((start, start), "bad_window"),
        ((start, "2037-01-01T00:00:00Z"), "bad_window"),
        (("2026-01-01T00:00:00.500Z", end), "bad_time"), ((datetime(2026, 1, 1), end), "bad_time"),
        ((datetime(2026, 1, 1, tzinfo=OffsetlessTz()), end), "bad_time"),
        ((20260101, end), "bad_time")):
        with raises_code(ValidationError, code):
            report(store, *args)
    for bad_limit in (0, -1, 1001, True, 1.5, "3", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            report(store, start, end, limit=bad_limit)
    if broken_tz:
        assert_broken_tz_refused(report, store, end)  # type: ignore[arg-type]
    if microsecond:
        with raises_code(ValidationError, "bad_time"):
            report(store, datetime(2026, 1, 1, microsecond=1, tzinfo=timezone.utc), end)
    for name, code in (filters or {}).items():
        with raises_code(NotFoundError, f"{name.removesuffix('_code')}_not_found"):
            report(store, start, end, **{name: code})
    if option is not None:
        for value in option[1]:
            with raises_code(ValidationError, "bad_int"):
                report(store, start, end, **{option[0]: value})
    if blank:
        with raises_code(ValidationError, "blank"):
            report(store, start, end, **blank)
def seed_monthly_damage_hires(store: Store, customer: int,
    first_asset: int | Sequence[int], second_asset: int | Sequence[int], *,
    first_damaged: Sequence[int], second_damaged: Sequence[int], first_gross_cents: int,
    second_gross_cents: int, second_customer: int | None = None, per_month: int = 2) -> int:
    """Monthly hires per stream, Jan-Jun 2026; returns first damaged id."""
    rental_id = 0
    first_damage = 0
    for month in range(1, 7):
        for index in range(per_month):
            for is_first, stream_customer, asset, pattern, gross in (
                (True, customer, first_asset, first_damaged, first_gross_cents),
                (False, customer if second_customer is None else second_customer,
                 second_asset, second_damaged, second_gross_cents)):
                rental_id += 1
                asset_ids = [asset] if isinstance(asset, int) else list(asset)
                insert_returned_rental(store, rental_id, stream_customer, asset_ids,
                    checked_out_at=f"2026-{month:02d}-08T00:00:00Z",
                    due_at=f"2026-{month:02d}-10T00:00:00Z",
                    deposit_held_cents=50000 * len(asset_ids))
                if index < pattern[month - 1]:
                    damage_at = f"2026-{month:02d}-10T00:00:00Z"
                    insert_charge(store, rental_id, "damage", gross, damage_at)
                    if is_first and not first_damage:
                        first_damage = rental_id
    return first_damage
def empty_trend_report(tmp_path: Path, report: Callable[..., dict[str, Any]],
    start: Any, end: Any, **kwargs: Any) -> dict[str, Any]:
    """A trend report over a brand-new store."""
    fresh = Store.open(tmp_path / "empty.db")
    try:
        return report(fresh, start, end, **kwargs)
    finally:
        fresh.close()
PAYMENT_TREND_MONEY_KEYS = ("payments_cents", "refunds_cents", "net_cash_cents",
    "writeoff_cents", "deposit_cents", "deposit_refund_cents")
def assert_payment_totals_reconcile(totals: dict[str, Any], *parts: str,
    keys: Sequence[str] = PAYMENT_TREND_MONEY_KEYS) -> None:
    """The named parts (key prefixes, ``""`` for scope) sum to window totals."""
    for key in keys:
        assert sum(totals[f"{part}{key}"] for part in parts) == totals[f"window_{key}"]
def assert_trend_validation_seeded(report: Callable[..., dict[str, Any]], store: Store,
        start: Any, end: Any, seed: Callable[[Store], Any], *entities: str) -> None:
    """Window refusals on the empty store, then unknown filters seeded."""
    assert_trend_validation(report, store, start, end)
    seed(store)
    assert_unknown_trend_filters(report, store, start, end, *entities)
def insert_still_out_hire(store: Store, customer: int, asset_ids: Sequence[int], *,
    rental_id: int = 900) -> None:
    """One hire still out past due at the June 2026 window end."""
    fulfilled_rental_row(
        store, customer, starts_at="2026-06-18T00:00:00Z",
        ends_at="2026-06-20T00:00:00Z", reservation_created_at="2026-06-01T00:00:00Z",
        checked_out_at="2026-06-18T00:00:00Z", due_at="2026-06-20T00:00:00Z",
        returned_at=None, status="out", deposit_held_cents=50000 * len(asset_ids),
        rental_created_at="2026-06-18T00:00:00Z", reservation_status="confirmed",
        reservation_id=rental_id, rental_id=rental_id, asset_ids=list(asset_ids))
    store.connection.commit()
def assert_broken_tz_refused(report: Callable[..., dict[str, Any]], store: Store,
    end: datetime) -> None:
    """Broken and wide tzinfo starts refuse typed ``bad_time``."""
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            report(store, datetime(2026, 1, 1, tzinfo=bad), end)


def assert_month_fields(months: Sequence[dict[str, Any]], **expected: Any) -> None:
    """Exact month series for the named fields, in month order."""
    for field, values in expected.items():
        assert month_field(months, field) == values, field
# fmt: on


def explicit_kit_reservation_row(
    store: Store,
    reservation_id: int,
    asset_ids: list[int],
    starts: datetime,
    ends: datetime,
    status: str = "confirmed",
) -> None:
    with store.transaction():
        reservation_row(
            store,
            1,
            asset_ids,
            created_at=CREATED,
            starts_at=stamp(starts),
            ends_at=stamp(ends),
            status=status,
            quoted_cents=0,
            reservation_id=reservation_id,
        )


def february_payment_row(
    store: Store,
    customer_id: int,
    rental_id: int | None,
    kind: str,
    amount_cents: int,
    note: str = "",
) -> None:
    payment_row(store, customer_id, rental_id, kind, amount_cents, "2026-02-20T09:00:00Z", note)


def assert_offset_report_read_only(store: Store, report: Any, as_of: Any) -> None:
    """Offset text and the aware instant name one moment; reading writes nothing."""
    before = audit_count(store)
    by_offset = report(store, as_of="2026-07-01T11:00:00+02:00")
    aware = report(store, as_of=datetime(2026, 7, 1, 9, 0, tzinfo=timezone.utc))
    assert by_offset == aware == report(store, as_of=as_of)
    assert audit_count(store) == before


def assert_offset_window_equivalent(
    report_fn: Callable[..., dict[str, Any]], store: Store, start: Any, end: Any, *args: Any
) -> None:
    """Offset text for the window reads exactly as the plain moments."""
    by_text = report_fn(store, "2026-02-02T11:00:00+02:00", "2026-02-12T11:00:00+02:00", *args)
    assert by_text == report_fn(store, start, end, *args)


def assert_risk_limit_rows(
    store: Store,
    report_fn: Callable[..., dict[str, Any]],
    rows_fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
    as_of: str,
    top_two: list[str],
    totals_key: str,
    totals_value: int,
) -> None:
    """Limit caps the customer list only; rows flatten and refuse foreign reports."""
    report = report_fn(store, as_of=as_of, limit=2)
    customers = report["customers"]
    assert isinstance(customers, list)
    assert [row["customer_code"] for row in customers] == top_two
    totals = report["totals"]
    assert isinstance(totals, dict)
    assert totals["rated_count"] == 4
    assert totals[totals_key] == totals_value
    rows = rows_fn(report_fn(store, as_of=as_of))
    assert rows[0]["customer_code"] == top_two[0]
    assert rows[0]["risk_score"] == 85.0
    assert rows[-1]["band"] == "unrated"
    with raises_code(ValidationError, "bad_report"):
        rows_fn({"customers": [{"customer_code": "X-1"}]})
    with raises_code(ValidationError, "bad_report"):
        rows_fn({})


def assert_risk_single(
    store: Store,
    single_fn: Callable[..., dict[str, Any]],
    as_of: str,
    code: str,
    score: float,
) -> None:
    """One customer keeps rank 2; unknown and future customers are refused."""
    single = single_fn(store, code, as_of=as_of)
    assert single["rank"] == 2
    assert single["risk_score"] == score
    assert single["as_of"] == as_of
    with raises_code(NotFoundError, "customer_not_found"):
        single_fn(store, "NOPE-1", as_of=as_of)
    with raises_code(ValidationError, "bad_time"):
        single_fn(store, "FUTURE-1", as_of=as_of)


def assert_risk_offset_read_only(
    store: Store, report_fn: Callable[..., dict[str, Any]], as_of: str
) -> None:
    """An offset as_of reads as the same instant and writes no audit row."""
    before = audit_count(store)
    report = report_fn(store, as_of="2026-07-01T11:00:00+02:00")
    assert report["as_of"] == as_of
    assert audit_count(store) == before


def assert_risk_empty(
    store: Store,
    report_fn: Callable[..., dict[str, Any]],
    as_of: str,
    totals_key: str,
    *,
    watchlist: bool = False,
) -> None:
    """An empty store rates nobody and totals zero money at risk."""
    report = report_fn(store, as_of=as_of)
    totals = report["totals"]
    assert isinstance(totals, dict)
    if watchlist:
        assert totals["customer_count"] == 0
    assert totals["average_score"] is None
    assert totals["median_score"] is None
    assert totals[totals_key] == 0
    assert report["customers"] == []
    if watchlist:
        assert report["watchlist"] == []


def assert_growth_validation(
    report: Callable[..., dict[str, Any]],
    world: Store,
    start: str,
    end: str,
    *,
    bool_limit: bool = False,
) -> None:
    """The window/limit/time refusals and offset reading growth reports share."""
    cases: list[tuple[str, Callable[[], object]]] = [
        ("bad_window", lambda: report(world, end, start)),
        ("bad_int", lambda: report(world, start, end, limit=10**5000)),
    ]
    if bool_limit:
        cases.append(("bad_int", lambda: report(world, start, end, limit=True)))
    cases.append(("bad_time", lambda: report(world, "2026-03-01T00:00:00.500Z", end)))
    assert_validation_refusals(*cases)
    with raises_code(ValidationError, "bad_time"):
        report(world, datetime(2026, 3, 1, tzinfo=OffsetlessTz()), end)
    offset = report(world, datetime(2026, 3, 1, tzinfo=timezone(timedelta(hours=2))), end)
    assert offset["starts_at"] == "2026-02-28T22:00:00Z"


def assert_depot_rows(
    report_fn: Callable[..., dict[str, Any]],
    rows_fn: Callable[[dict[str, Any]], list[dict[str, Any]]],
    world: Store,
    start: datetime,
    end: datetime,
    first_reasons: str,
) -> None:
    """Depot rows flatten in rank order and refuse foreign reports."""
    rows = rows_fn(report_fn(world, start, end))
    assert [row["depot_code"] for row in rows] == ["NORTH", "SOUTH", "EAST", "WEST"]
    assert rows[0]["reasons"] == first_reasons
    assert rows[3]["rank"] is None
    with raises_code(ValidationError, "bad_report"):
        rows_fn({"depots": [{"depot_code": "NORTH"}]})
    with raises_code(ValidationError, "bad_report"):
        rows_fn({})
