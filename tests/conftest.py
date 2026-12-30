"""Shared fixtures and helpers; seeders and CLI drivers re-exported.

The schema is built once per session by the real ``Store.open`` (all
numbered migrations), and every test receives its own clean copy of that
database through ``Connection.backup`` into its own file. Rebuilding every
migration for every test was the bulk of the suite's run time; a backup
copy carries the identical schema and seed rows. Tests that exercise
migrations or opening a new database file call ``Store.open`` themselves
and still build from scratch.
"""

from __future__ import annotations  # noqa: I001

import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any

import pytest

# fmt: off
from cli_drivers import (  # noqa: F401  (re-exported for the test suite)
    CLI_ACTOR, DRILL_CLI_ASSET, GENERATOR_CLI_ASSET, WIDE_REPORT_WINDOW, CliAsset, add_customer_cli,
    balances_row_cli, checkout_cli, claim_summary_cli, cli_ok, complete_delivery_cli,
    confirm_reservation_cli, confirm_reservation_result_cli, create_reservation_cli,
    create_service_plan_cli, customer_balance_cli, deliver_rental_cli, doctor_report_cli,
    handover_cli, hire_cli, import_customers_cli, insurance_claim_summary_cli,
    maintenance_forecast_cli, missing_documents_cli, missing_photos_cli, outstanding_balances_cli,
    pay_rental_cli, payment_reminder_schedule_cli, purchase_receipt_file, quote_reservation_cli,
    receive_one_asset_cli, receive_purchase_order_cli, record_quote_cli, refund_deposit_cli,
    register_document_cli, register_photo_cli, report_cli, return_rental_cli, revenue_report_cli,
    rows_by_code, run_cli, run_cli_json, schedule_delivery_cli, schedule_maintenance_cli, seed_cli,
    settle_damage_claim_cli, settle_rental_cli, show_invoice_cli, show_rental_cli, stocktake_cli,
    totals_by_kind, utilization_report_cli, window_cli_args, write_json_file)
from cli_report_drivers import entry_by_code, months_by_label  # noqa: F401
from kitward import bookings, ledger
from kitward.errors import ValidationError
from kitward.private_file import create_private_file
from kitward.store import Store
from seeders import (  # noqa: F401  (re-exported for the test suite)
    CREATED, START, UTC, at, ensure_depot_category, insert_asset, insert_category, insert_charge,
    insert_customer, insert_depot, insert_maintenance, insert_maintenance_order, insert_payment,
    insert_purchase_order, insert_reservation, insert_returned_rental, insert_transfer,
    insert_vendor, seed_fleet, seed_registry_fleet, set_asset_status, set_reservation_status, stamp)
from trend_seeders import (  # noqa: F401  (re-exported for the test suite)
    assert_fields, assert_insurance_fleet_totals, assert_warranty_fleet_totals,
    corrupt_insurance_marker, corrupt_warranty_marker, insert_kit, month_field,
    seed_discount_registry, seed_insurance_trend_world, seed_warranty_trend_world)
# fmt: on


@pytest.fixture(scope="session")
def template_store() -> Iterator[Store]:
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
def actor() -> str:
    return "tester"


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
def raises_code(error: type[Exception], code: str) -> Iterator[Any]:
    """Assert a typed refusal: the exception type and its stable code."""
    with pytest.raises(error) as caught:
        yield caught
    assert caught.value.code == code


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
def book_reservation(store: Store, customer: int, lines: list[tuple[int, int]], *,
    created: str, starts: str, ends: str, status: str = "confirmed",
    quoted_cents: int = 10000, deposit_cents: int = 0) -> int:
    """One booking whose creation instant is set after seeding."""
    reservation = insert_reservation(store, customer, lines, starts_at=starts, ends_at=ends,
        status=status, quoted_cents=quoted_cents, deposit_cents=deposit_cents)
    sql = "UPDATE reservations SET created_at = ? WHERE id = ?"
    store.connection.execute(sql, (created, reservation))
    return reservation
def book_with_notice(store: Store, customer: int, asset: int | Sequence[int], *, created: str,
    starts: str, ends: str, status: str, quoted_cents: int, daily_rate_cents: int,
    notice_days: float | None = None) -> int:
    """One booking; cancellation audit row when notice is given."""
    asset_ids = [asset] if isinstance(asset, int) else list(asset)
    lines = [(asset_id, daily_rate_cents) for asset_id in asset_ids]
    reservation = book_reservation(store, customer, lines, created=created, starts=starts,
        ends=ends, status=status, quoted_cents=quoted_cents)
    if notice_days is not None:
        start = datetime.strptime(starts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        cancelled = start - timedelta(days=notice_days)
        store.connection.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES ('op', 'reservation.cancelled', 'reservation', ?, '', ?)",
            (reservation, cancelled.strftime("%Y-%m-%dT%H:%M:%SZ")))
    return reservation
def by_code(rows: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """Report entries indexed by their code field, for exact assertions."""
    return {str(row[key]): row for row in rows}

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
def assert_trend_validation(report: Callable[..., dict[str, Any]], store: Store,
    start: str, end: str) -> None:
    """The window/time/limit refusals every monthly trend report shares."""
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
def hire_returned_at(store: Store, rental_id: int, customer: int,
    asset_ids: Sequence[int], *, checked_out_at: str, due_at: str, returned_at: str,
    deposit_held_cents: int | None = None, daily_rate_cents: int = 10000,
    line_deposit_cents: int = 50000, late_charge_cents: int = 0) -> None:
    """A returned hire whose return instant is set apart from its due instant."""
    held = 50000 * len(asset_ids) if deposit_held_cents is None else deposit_held_cents
    insert_returned_rental(store, rental_id, customer, list(asset_ids),
        checked_out_at=checked_out_at, due_at=due_at, deposit_held_cents=held,
        daily_rate_cents=daily_rate_cents, line_deposit_cents=line_deposit_cents)
    sql = "UPDATE rentals SET returned_at = ? WHERE id = ?"
    store.connection.execute(sql, (returned_at, rental_id))
    if late_charge_cents:
        insert_charge(store, rental_id, "late", late_charge_cents, returned_at)
def seed_monthly_late_hires(store: Store, customer: int, first_assets: Sequence[int],
    second_assets: Sequence[int], *, first_late: Sequence[int],
    second_late: Sequence[int], first_charged_cents: int, second_charged_cents: int) -> None:
    """Two hires a month per stream, Jan-Jun 2026, late per pattern."""
    rental_id = 0
    for month in range(1, 7):
        for index in range(2):
            for assets, pattern, charged in ((first_assets, first_late, first_charged_cents),
                    (second_assets, second_late, second_charged_cents)):
                rental_id += 1
                due = datetime(2026, month, 10, tzinfo=timezone.utc)
                late = index < pattern[month - 1]
                returned = due + timedelta(days=2, hours=2) if late else due
                returned_text = returned.strftime("%Y-%m-%dT%H:%M:%SZ")
                hire_returned_at(store, rental_id, customer, assets,
                    checked_out_at=f"2026-{month:02d}-08T00:00:00Z",
                    due_at=due.strftime("%Y-%m-%dT%H:%M:%SZ"), returned_at=returned_text)
                if late:
                    insert_charge(store, rental_id, "late", charged, returned_text)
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
def seed_monthly_charges(store: Store, rental: int, kind: str,
    amounts: Sequence[int], day: int = 5) -> None:
    """One charge a month from January 2026, on the given day at 09:00."""
    for month, amount in enumerate(amounts, start=1):
        insert_charge(store, rental, kind, amount, f"2026-{month:02d}-{day:02d}T09:00:00Z")
def hire_in_month(store: Store, rental_id: int, customer: int,
    asset_ids: Sequence[int], month: int, *, held: int = 0, due_day: int = 10,
    line_deposit_cents: int = 50000) -> None:
    """Returned hire out on the 2nd of a 2026 month, due on ``due_day``."""
    insert_returned_rental(store, rental_id, customer, list(asset_ids),
        checked_out_at=f"2026-{month:02d}-02T09:00:00Z",
        due_at=f"2026-{month:02d}-{due_day:02d}T09:00:00Z", deposit_held_cents=held,
        line_deposit_cents=line_deposit_cents)
def seed_monthly_deposit_hires(store: Store, customer: int, assets: Sequence[int],
    first_id: int, held: Sequence[int], required: Sequence[int] | None = None) -> None:
    """Monthly returned hires from Jan 2026, out 2nd, due 9th."""
    for offset, amount in enumerate(held):
        hire_in_month(store, first_id + offset, customer, assets, offset + 1, held=amount,
            due_day=9, line_deposit_cents=amount if required is None else required[offset])
def seed_monthly_invoice_hires(store: Store, customer: int, assets: Sequence[int],
    first_id: int, subtotals: Sequence[int], *, held: int | Sequence[int] = 0,
    shortfall: int = 0, paid_amounts: Sequence[int] | None = None) -> None:
    """Monthly hires from Jan 2026: rental charge day 5, paid with 10% tax
    day 11; ``shortfall`` underpays the last month, ``paid_amounts`` overrides."""
    for offset, subtotal in enumerate(subtotals):
        month, rental_id = offset + 1, first_id + offset
        held_cents = held[offset] if isinstance(held, Sequence) else held
        hire_in_month(store, rental_id, customer, assets, month, held=held_cents)
        insert_charge(store, rental_id, "rental", subtotal, f"2026-{month:02d}-05T09:00:00Z")
        paid = subtotal + subtotal // 10 - (shortfall if offset == len(subtotals) - 1 else 0)
        if paid_amounts is not None:
            paid = paid_amounts[offset]
        insert_payment(store, customer, rental_id, "payment", paid,
                       f"2026-{month:02d}-11T09:00:00Z")
def insert_rental_less_payment(store: Store, customer: int, kind: str, amount: int,
    instant: str, note: str = "") -> None:
    """One payment with no rental: unattributed, never guessed."""
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, note, "
        "created_at) VALUES (?, NULL, ?, ?, ?, ?)", (customer, kind, amount, note, instant))
    store.connection.commit()
def empty_trend_report(tmp_path: Path, report: Callable[..., dict[str, Any]],
    start: Any, end: Any, **kwargs: Any) -> dict[str, Any]:
    """A trend report over a brand-new store."""
    fresh = Store.open(tmp_path / "empty.db")
    try:
        return report(fresh, start, end, **kwargs)
    finally:
        fresh.close()
def seed_payment_trend_hires(store: Store, customer: int, first_assets: Sequence[int],
    second_assets: Sequence[int], third_assets: Sequence[int], *,
    first_payments: Sequence[int], refund_cents: int, writeoff_cents: int,
    deposit_cents: int) -> None:
    """Four hires, Jan-Apr 2026: first pays ``first_payments`` monthly,
    second declines 40k to 10k, rest partly unattributed."""
    hires = ((1, first_assets, "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z", deposit_cents),
        (2, second_assets, "2026-01-02T09:00:00Z", "2026-04-09T09:00:00Z", 0),
        (3, third_assets, "2026-01-03T09:00:00Z", "2026-01-09T09:00:00Z", 0),
        (4, (), "2026-02-02T09:00:00Z", "2026-02-09T09:00:00Z", 0))
    for rental_id, assets, checked_out, due, held in hires:
        insert_returned_rental(store, rental_id, customer, list(assets),
            checked_out_at=checked_out, due_at=due, deposit_held_cents=held)
    monthly = ((1, first_payments), (2, (40000, 30000, 20000, 10000)))
    for rental_id, payments in monthly:
        for month, amount in enumerate(payments, start=1):
            insert_payment(store, customer, rental_id, "payment", amount,
                           f"2026-{month:02d}-05T09:00:00Z")
    extras = ((1, "refund", refund_cents, "2026-02-06T09:00:00Z", "goodwill"),
        (1, "writeoff", writeoff_cents, "2026-03-06T09:00:00Z", ""),
        (1, "deposit", deposit_cents, "2026-01-02T09:00:00Z", ""),
        (1, "refund", deposit_cents, "2026-04-10T09:00:00Z", "deposit refund"),
        (1, "payment", 999999, "2025-12-31T23:59:59Z", ""),  # before the window
        (1, "payment", 888888, "2026-05-01T00:00:00Z", ""),  # end excluded
        (3, "payment", 10001, "2026-01-05T09:00:00Z", ""),
        (4, "payment", 7777, "2026-02-05T09:00:00Z", ""),
        (4, "refund", 777, "2026-03-05T09:00:00Z", "goodwill"))
    for rental_id, kind, amount, instant, note in extras:
        insert_payment(store, customer, rental_id, kind, amount, instant, note)
    store.connection.execute(
        "UPDATE payments SET method = 'card' WHERE rental_id = 1 AND amount_cents = ?",
        (first_payments[1],))
    store.connection.execute(
        "INSERT INTO payments(customer_id, rental_id, kind, amount_cents, created_at) "
        "VALUES (?, NULL, 'payment', 3333, '2026-03-07T09:00:00Z')", (customer,))
    store.connection.commit()
PAYMENT_TREND_MONEY_KEYS = ("payments_cents", "refunds_cents", "net_cash_cents",
    "writeoff_cents", "deposit_cents", "deposit_refund_cents")
INVOICE_TREND_MONEY_KEYS = ("subtotal_cents", "adjustments_cents", "tax_cents", "total_cents",
    "payments_applied_cents", "balance_due_cents", "deposit_held_cents",
    "deposit_refunded_cents", "deposit_remaining_cents")
def assert_payment_totals_reconcile(totals: dict[str, Any], *parts: str,
    keys: Sequence[str] = PAYMENT_TREND_MONEY_KEYS) -> None:
    """The named parts (key prefixes, ``""`` for scope) sum to window totals."""
    for key in keys:
        assert sum(totals[f"{part}{key}"] for part in parts) == totals[f"window_{key}"]
def seed_cash_trend_streams(store: Store, growing_customer: int, growing_assets: Sequence[int],
    declining_customer: int, declining_assets: Sequence[int]) -> None:
    """Rentals 1-2, Jan-Apr 2026: one grows 10k to 40k, one declines."""
    streams = ((1, growing_customer, growing_assets, (10000, 20000, 30000, 40000), 50_000),
        (2, declining_customer, declining_assets, (40000, 30000, 20000, 10000), 0))
    for rental_id, customer, assets, amounts, deposit in streams:
        insert_returned_rental(store, rental_id, customer, list(assets),
            checked_out_at="2026-01-02T09:00:00Z", due_at="2026-04-09T09:00:00Z",
            deposit_held_cents=deposit)
        for month, amount in enumerate(amounts, start=1):
            insert_payment(store, customer, rental_id, "payment", amount,
                           f"2026-{month:02d}-05T09:00:00Z")
    insert_payment(store, growing_customer, 1, "refund", 5000, "2026-02-06T09:00:00Z", "goodwill")
    insert_payment(store, growing_customer, 1, "writeoff", 7000, "2026-03-06T09:00:00Z")
    insert_payment(store, growing_customer, 1, "deposit", 50000, "2026-01-02T09:00:00Z")
    insert_payment(store, growing_customer, 1, "refund", 50000, "2026-04-10T09:00:00Z",
                   "deposit refund")
    insert_payment(store, growing_customer, 1, "payment", 999999, "2025-12-31T23:59:59Z")  # before
    insert_payment(store, growing_customer, 1, "payment", 888888, "2026-05-01T00:00:00Z")  # end
    store.connection.execute(
        "UPDATE payments SET method = 'card' WHERE rental_id = 1 AND amount_cents = 20000")
    store.connection.commit()
def insert_still_out_hire(store: Store, customer: int, asset_ids: Sequence[int], *,
    rental_id: int = 900) -> None:
    """One hire still out past due at the June 2026 window end."""
    execute = store.connection.execute
    execute(
        "INSERT INTO reservations(id, customer_id, starts_at, ends_at, status, created_at) "
        "VALUES (?, ?, '2026-06-18T00:00:00Z', '2026-06-20T00:00:00Z', 'confirmed', "
        "'2026-06-01T00:00:00Z')", (rental_id, customer))
    for asset_id in asset_ids:
        execute(
            "INSERT INTO reservation_lines(reservation_id, asset_id, daily_rate_cents, "
            "deposit_cents) VALUES (?, ?, 10000, 50000)", (rental_id, asset_id))
    execute(
        "INSERT INTO rentals(id, reservation_id, checked_out_at, due_at, returned_at, status, "
        "deposit_held_cents, created_at) VALUES (?, ?, '2026-06-18T00:00:00Z', "
        "'2026-06-20T00:00:00Z', NULL, 'out', ?, '2026-06-18T00:00:00Z')",
        (rental_id, rental_id, 50000 * len(asset_ids)))
    store.connection.commit()
def seed_invoice_trend_hires(store: Store, growing: tuple[int, Sequence[int]],
    declining: tuple[int, Sequence[int]], line_less_customer: int,
    shared: tuple[int, Sequence[int]] | None = None) -> None:
    """Invoice streams Jan-Apr 2026: growing 11k->44k invoiced at 10% tax,
    declining 44k->11k settled, line-less 8,555, window-end excluded."""
    customer, assets = growing
    seed_monthly_invoice_hires(store, customer, assets, 1, (10000, 20000, 30000, 40000),
        held=(5000, 6000, 0, 10000), paid_amounts=(11000, 12000, 33000, 50000))
    insert_charge(store, 2, "late", 1000, "2026-02-06T09:00:00Z")
    insert_charge(store, 2, "cleaning", -1000, "2026-02-07T09:00:00Z")
    insert_payment(store, customer, 1, "refund", 5000, "2026-01-12T09:00:00Z", "deposit refund")
    insert_payment(store, customer, 2, "refund", 2000, "2026-02-12T09:00:00Z", "Deposit Refund")
    seed_monthly_invoice_hires(store, declining[0], declining[1], 11, (40000, 30000, 20000, 10000))
    if shared is not None:
        customer, assets = shared
        hire_in_month(store, 21, customer, assets, 1, held=4001)
        insert_charge(store, 21, "rental", 10001, "2026-01-05T09:00:00Z")
        insert_payment(store, customer, 21, "payment", 11001, "2026-01-11T09:00:00Z")
        insert_payment(store, customer, 21, "refund", 4001, "2026-01-12T09:00:00Z",
                       "deposit refund")
    hire_in_month(store, 22, line_less_customer, [], 2, held=1000)
    insert_charge(store, 22, "rental", 7777, "2026-02-05T09:00:00Z")
    insert_payment(store, line_less_customer, 22, "payment", 8555, "2026-02-11T09:00:00Z")
    insert_payment(store, line_less_customer, 22, "refund", 1000, "2026-02-12T09:00:00Z",
                   "deposit refund")
    hire_in_month(store, 23, growing[0], growing[1], 5)  # returned at window end
    insert_charge(store, 23, "rental", 999999, "2026-04-05T09:00:00Z")
def credit_only_invoice_entry(tmp_path: Path, report: Callable[..., dict[str, Any]],
    start: Any, end: Any, key: str, *, kit_code: str | None = None) -> dict[str, Any]:
    """One credit-only hire's entry at 10% tax: no tax, no tax credit."""
    fresh = Store.open(tmp_path / "credit.db")
    try:
        depot, category = insert_depot(fresh, "NORTH"), insert_category(fresh, "POWER")
        customer = insert_customer(fresh, "CUST-1")
        asset = insert_asset(fresh, "GEN-1", depot, category)
        if kit_code is not None:
            insert_kit(fresh, kit_code, [asset])
        hire_in_month(fresh, 1, customer, [asset], 1)
        insert_charge(fresh, 1, "other", -5000, "2026-01-05T09:00:00Z")
        return report(fresh, start, end, tax_percent=10)[key][0]
    finally:
        fresh.close()
def assert_broken_tz_refused(report: Callable[..., dict[str, Any]], store: Store,
    end: datetime) -> None:
    """Broken and wide tzinfo starts refuse typed ``bad_time``."""
    for bad in (BrokenTz(), WideTz()):
        with raises_code(ValidationError, "bad_time"):
            report(store, datetime(2026, 1, 1, tzinfo=bad), end)

def assert_invoice_trend_validation(
    report: Callable[..., dict[str, Any]], store: Store, start: datetime, end: datetime) -> None:
    """Trend window refusals plus the tax-percent and broken-tzinfo refusals."""
    assert_trend_validation(report, store, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z")
    for bad_tax in (-1, 101, True, 1.5, "10", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            report(store, start, end, tax_percent=bad_tax)
    assert_broken_tz_refused(report, store, end)

def book_discount(store: Store, customer: int, lines: list[tuple[int, int]], month: int,
    quoted_cents: int, *, days: int = 2, status: str = "confirmed", created_day: int = 2,
    start_day: int = 5) -> None:
    """One discount-trend booking created in a 2026 month at 09:00."""
    book_reservation(store, customer, lines,
        created=f"2026-{month:02d}-{created_day:02d}T09:00:00Z",
        starts=f"2026-{month:02d}-{start_day:02d}T09:00:00Z",
        ends=f"2026-{month:02d}-{start_day + days:02d}T09:00:00Z", status=status,
        quoted_cents=quoted_cents)

def book_monthly_discounts(store: Store, customer: int, lines: list[tuple[int, int]],
    quoted: Sequence[int], *, statuses: Sequence[str] | None = None, created_day: int = 2,
    start_day: int = 5) -> None:
    """Monthly two-day bookings from Jan 2026 at the given quotes."""
    for month, amount in enumerate(quoted, start=1):
        status = "confirmed" if statuses is None else statuses[month - 1]
        book_discount(store, customer, lines, month, amount, status=status,
                      created_day=created_day, start_day=start_day)

def assert_month_fields(months: Sequence[dict[str, Any]], **expected: Any) -> None:
    """Exact month series for the named fields, in month order."""
    for field, values in expected.items():
        assert month_field(months, field) == values, field
def assert_trend_validation_with_tz(
    report: Callable[..., dict[str, Any]], store: Store, end: datetime) -> None:
    """Trend window refusals plus the broken/wide tzinfo refusals."""
    assert_trend_validation(report, store, "2026-01-01T00:00:00Z", "2026-05-01T00:00:00Z")
    assert_broken_tz_refused(report, store, end)
assert_discount_trend_validation = assert_trend_validation_with_tz
def assert_reasons(entry: dict[str, Any], *reasons: str) -> None:
    """Each named reason present in the entry's reasons."""
    for reason in reasons:
        assert reason in entry["reasons"], reason
def assert_kit_trend_rows(rows_fn: Callable[..., list[dict[str, Any]]],
    report: dict[str, Any], field: str, total: int, first_code: str, *,
    key: str = "kit_code", count: int = 16, collection: str | None = None) -> None:
    """Entity-month rows summing to the total; foreign reports refused."""
    rows = rows_fn(report)
    assert len(rows) == count and sum(int(row[field]) for row in rows) == total
    assert rows[0][key] == first_code and rows[0]["rank"] == 1
    collection = collection or ("kits" if key == "kit_code" else "categories")
    for foreign in ({collection: [{key: "X", "months": [{}]}]}, {}):
        with raises_code(ValidationError, "bad_report"):
            rows_fn(foreign)
def assert_kit_trend_partial_offset(report_fn: Callable[..., dict[str, Any]],
    store: Store, end: datetime, totals_key: str, totals_value: int) -> dict[str, Any]:
    """Partial months flagged incomplete; offset spelling normalised."""
    partial = report_fn(store, datetime(2026, 1, 15, tzinfo=timezone.utc),
                        datetime(2026, 2, 15, tzinfo=timezone.utc))
    assert month_field(partial["months"], "complete") == [False, False]
    offset = report_fn(store, "2026-01-01T02:00:00+02:00", end)
    assert offset["starts_at"] == "2026-01-01T00:00:00Z"
    assert offset["totals"][totals_key] == totals_value
    return partial
def seed_discount_trend_bookings(store: Store, customer: int, up: int,
    shared: list[tuple[int, int]], down: int, premium: int) -> None:
    """Discount bookings Jan-Apr 2026: growing, shared, declining, premium."""
    days = {"created_day": 5, "start_day": 10}
    book_monthly_discounts(store, customer, [(up, 50000)], (90000, 80000, 70000, 60000), **days)
    book_discount(store, customer, shared, 1, 10001, **days)
    book_reservation(store, customer, [(up, 50000)], created="2026-05-01T00:00:00Z",
        starts="2026-05-10T09:00:00Z", ends="2026-05-12T09:00:00Z", quoted_cents=1)
    book_monthly_discounts(store, customer, [(down, 50000)], (60000, 70000, 80000, 90000), **days)
    book_discount(store, customer, [(premium, 5000)], 1, 11000, **days)
    book_discount(store, customer, [(premium, 0)], 2, 500, **days)
    book_discount(store, customer, [], 2, 7777, **days)
# fmt: on
