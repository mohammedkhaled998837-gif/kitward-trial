"""SQLite persistence: one owner-only file, append-only migrations, audit
trail; multi-row writes run in one ``BEGIN IMMEDIATE`` transaction."""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import date, datetime
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import EnvironmentError_, NotFoundError, ValidationError
from kitward.private_file import create_private_file
from kitward.schema_migrations import LATER_MIGRATIONS
from kitward.timeparse import UTC as UTC
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code, require_text

# Migrations are append-only, applied in order, each atomically; never edit a shipped one.
MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE depots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            address TEXT NOT NULL DEFAULT '',
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE customers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            contact TEXT NOT NULL DEFAULT '',
            credit_limit_cents INTEGER NOT NULL DEFAULT 0 CHECK (credit_limit_cents >= 0),
            blocked INTEGER NOT NULL DEFAULT 0 CHECK (blocked IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE assets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            category_id INTEGER NOT NULL REFERENCES categories(id),
            depot_id INTEGER NOT NULL REFERENCES depots(id),
            serial TEXT NOT NULL DEFAULT '',
            daily_rate_cents INTEGER NOT NULL CHECK (daily_rate_cents >= 0),
            deposit_cents INTEGER NOT NULL CHECK (deposit_cents >= 0),
            replacement_cents INTEGER NOT NULL CHECK (replacement_cents >= 0),
            meter_hours INTEGER NOT NULL DEFAULT 0 CHECK (meter_hours >= 0),
            service_interval_hours INTEGER CHECK (
                service_interval_hours IS NULL OR service_interval_hours > 0
            ),
            last_service_meter INTEGER NOT NULL DEFAULT 0 CHECK (last_service_meter >= 0),
            status TEXT NOT NULL DEFAULT 'available'
                CHECK (status IN ('available', 'maintenance', 'retired', 'lost')),
            created_at TEXT NOT NULL
        );
        CREATE TABLE kits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE kit_items (
            kit_id INTEGER NOT NULL REFERENCES kits(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            PRIMARY KEY (kit_id, asset_id)
        );
        CREATE TABLE reservations (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'confirmed', 'cancelled', 'fulfilled', 'expired')),
            quoted_cents INTEGER NOT NULL DEFAULT 0 CHECK (quoted_cents >= 0),
            deposit_cents INTEGER NOT NULL DEFAULT 0 CHECK (deposit_cents >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE TABLE reservation_lines (
            reservation_id INTEGER NOT NULL REFERENCES reservations(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            daily_rate_cents INTEGER NOT NULL CHECK (daily_rate_cents >= 0),
            deposit_cents INTEGER NOT NULL CHECK (deposit_cents >= 0),
            PRIMARY KEY (reservation_id, asset_id)
        );
        CREATE TABLE rentals (
            id INTEGER PRIMARY KEY,
            reservation_id INTEGER NOT NULL UNIQUE REFERENCES reservations(id),
            checked_out_at TEXT NOT NULL,
            due_at TEXT NOT NULL,
            returned_at TEXT,
            status TEXT NOT NULL DEFAULT 'out' CHECK (status IN ('out', 'returned')),
            deposit_held_cents INTEGER NOT NULL DEFAULT 0 CHECK (deposit_held_cents >= 0),
            created_at TEXT NOT NULL
        );
        CREATE TABLE charges (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('rental', 'late', 'damage', 'cleaning', 'delivery', 'other')),
            amount_cents INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE payments (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            rental_id INTEGER REFERENCES rentals(id),
            kind TEXT NOT NULL CHECK (kind IN ('payment', 'deposit', 'refund', 'writeoff')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE maintenance_orders (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            kind TEXT NOT NULL,
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'in_progress', 'done', 'cancelled')),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            meter_at_service INTEGER CHECK (meter_at_service IS NULL OR meter_at_service >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE TABLE inspections (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            rental_id INTEGER REFERENCES rentals(id),
            result TEXT NOT NULL CHECK (result IN ('pass', 'fail')),
            damage_cents INTEGER NOT NULL DEFAULT 0 CHECK (damage_cents >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE transfers (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            from_depot_id INTEGER NOT NULL REFERENCES depots(id),
            to_depot_id INTEGER NOT NULL REFERENCES depots(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'in_transit', 'received', 'cancelled')),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at),
            CHECK (from_depot_id <> to_depot_id)
        );
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity TEXT NOT NULL,
            entity_id INTEGER,
            detail TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_reservations_window ON reservations(starts_at, ends_at);
        CREATE INDEX idx_lines_asset ON reservation_lines(asset_id);
        CREATE INDEX idx_charges_rental ON charges(rental_id);
        CREATE INDEX idx_payments_customer ON payments(customer_id);
        CREATE INDEX idx_maintenance_asset ON maintenance_orders(asset_id, starts_at);
        CREATE INDEX idx_transfers_asset ON transfers(asset_id, starts_at);
        CREATE INDEX idx_audit_entity ON audit_log(entity, entity_id);
        """,
    ),
    (
        2,
        """
        CREATE TABLE waitlist_entries (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            starts_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'waiting'
                CHECK (status IN ('waiting', 'promoted', 'cancelled', 'expired')),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ends_at > starts_at)
        );
        CREATE TABLE notifications (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            kind TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            read_at TEXT
        );
        CREATE INDEX idx_waitlist_fifo ON waitlist_entries(status, created_at, id);
        CREATE INDEX idx_waitlist_asset ON waitlist_entries(asset_id, status);
        CREATE INDEX idx_waitlist_customer ON waitlist_entries(customer_id, asset_id, status);
        CREATE INDEX idx_notifications_customer
            ON notifications(customer_id, created_at, id);
        """,
    ),
    (
        3,
        """
        CREATE TABLE deliveries (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            kind TEXT NOT NULL CHECK (kind IN ('delivery', 'collection')),
            address TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'en_route', 'done', 'failed', 'cancelled')),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            completed_at TEXT
        );
        CREATE INDEX idx_deliveries_rental ON deliveries(rental_id, kind, status);
        CREATE INDEX idx_deliveries_schedule ON deliveries(scheduled_at, status);
        """,
    ),
    (
        4,
        """
        CREATE TABLE claims (
            id INTEGER PRIMARY KEY,
            rental_id INTEGER NOT NULL REFERENCES rentals(id),
            asset_id INTEGER NOT NULL REFERENCES assets(id),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'assessed', 'approved', 'settled', 'rejected')),
            claimed_cents INTEGER NOT NULL CHECK (claimed_cents >= 0),
            assessed_cents INTEGER CHECK (assessed_cents IS NULL OR assessed_cents >= 0),
            insurer TEXT NOT NULL DEFAULT '',
            policy_ref TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            settled_at TEXT
        );
        CREATE INDEX idx_claims_rental_asset ON claims(rental_id, asset_id, status);
        CREATE INDEX idx_claims_status ON claims(status, created_at, id);
        """,
    ),
    (
        5,
        """
        CREATE TABLE vendors (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            contact_email TEXT NOT NULL DEFAULT '',
            lead_time_days INTEGER NOT NULL DEFAULT 0 CHECK (lead_time_days >= 0),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            created_at TEXT NOT NULL
        );
        CREATE TABLE purchase_orders (
            id INTEGER PRIMARY KEY,
            vendor_id INTEGER NOT NULL REFERENCES vendors(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN (
                    'draft', 'placed', 'partially_received', 'received', 'cancelled'
                )),
            ordered_at TEXT,
            expected_at TEXT,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE purchase_order_lines (
            id INTEGER PRIMARY KEY,
            po_id INTEGER NOT NULL REFERENCES purchase_orders(id),
            category_id INTEGER NOT NULL REFERENCES categories(id),
            description TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
            received_quantity INTEGER NOT NULL DEFAULT 0
                CHECK (received_quantity >= 0 AND received_quantity <= quantity)
        );
        CREATE INDEX idx_purchase_orders_vendor
            ON purchase_orders(vendor_id, status, id);
        CREATE INDEX idx_purchase_order_lines_po ON purchase_order_lines(po_id, id);
        """,
    ),
    *LATER_MIGRATIONS,
)


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def now_text() -> str:
    return format_instant(utc_now())


def _shop_zone(store: Store) -> ZoneInfo:
    """The configured shop timezone; UTC until the shop is set up.

    An unreadable setting is an error, never a silent fallback: judging
    a money event against the wrong day would refuse real money or
    accept money dated before it happened.
    """
    try:
        row = store.fetch_one("SELECT timezone FROM shop_settings WHERE id = 1")
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            "shop settings could not be read; the shop day is unknown, not UTC",
            code="shop_settings_read_failed",
        ) from exc
    if row is None:
        return ZoneInfo("UTC")
    name = row["timezone"]
    if not isinstance(name, str) or not name.strip():
        raise ValidationError(
            f"configured shop timezone {name!r} is unreadable", code="bad_timezone"
        )
    try:
        return ZoneInfo(name.strip())
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(
            f"configured shop timezone {name!r} is not a known IANA timezone",
            code="bad_timezone",
        ) from exc


def shop_today(store: Store) -> date:
    """Today in the shop timezone: the one day every money rule reads."""
    return utc_now().astimezone(_shop_zone(store)).date()


def shop_date(store: Store, moment: datetime) -> date:
    """The shop day a moment falls on, in the configured timezone."""
    return moment.astimezone(_shop_zone(store)).date()


def money_event_at_or_today(store: Store, event_at: datetime) -> datetime:
    """A scheduled money event's date: its own day, never after today.

    A trip that already happened keeps its trip day, so its fee
    lands in that month however late it is recorded; a trip still
    to come is charged today, the day the money is recorded, at
    the trip's own time of day in the shop timezone.
    """
    zone = _shop_zone(store)
    local = event_at.astimezone(zone)
    today = shop_today(store)
    if local.date() <= today:
        return event_at
    return datetime.combine(today, local.timetz())


def refuse_future_money_event(store: Store, event_at: datetime, *, event: str) -> None:
    """Refuse a money event dated after today in the shop timezone.

    Checkout, return, settlement, charge, refund and deposit money
    cannot be recorded before it happens. Future bookings and report
    windows are plans, not money events, and never pass through here.
    Callers run this before any write, inside their one transaction,
    so a refusal changes zero rows.
    """
    if not isinstance(event_at, datetime) or event_at.tzinfo is None:
        raise ValidationError(
            "event_at must be an aware datetime with an explicit offset", code="bad_time"
        )
    if event_at.microsecond:
        raise ValidationError("event_at must not carry fractional seconds", code="bad_time")
    event_date = event_at.astimezone(_shop_zone(store)).date()
    today = shop_today(store)
    if event_date > today:
        raise ValidationError(
            f"{event} dated {event_date.isoformat()} is after today "
            f"{today.isoformat()} in the shop timezone; a money event "
            "cannot be recorded before it happens",
            code="future_money_event",
        )


def _transaction_error(exc: sqlite3.Error) -> EnvironmentError_:
    code = "db_locked" if "locked" in str(exc) or "busy" in str(exc) else "db_transaction"
    return EnvironmentError_(f"database transaction failed: {exc}", code=code)


def _migration_statements(script: str) -> Iterator[str]:
    """Whole statements from a migration script; semicolons inside trigger
    bodies and string literals do not end a statement."""
    buffer = ""
    for char in script:
        buffer += char
        if char == ";" and sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    if buffer.strip():
        yield buffer


def _tighten_permissions(path: Path) -> None:
    """Drop group/other access, preserving the owner's own bits."""
    path.chmod(path.stat().st_mode & 0o700)


class Store:
    """A Kitward database. Open with :meth:`open`, close when done."""

    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._conn = connection
        self.path = path
        self._depth = 0

    @classmethod
    def open(cls, path: str | Path) -> Store:
        try:
            target = Path(path) if isinstance(path, (str, os.PathLike)) else None
        except (TypeError, ValueError):
            target = None
        if target is None:
            raise EnvironmentError_("database path must be a path", code="db_open")
        try:
            if str(target) != ":memory:":
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    if not target.is_file():
                        raise EnvironmentError_(f"cannot open {target}: not a file", code="db_open")
                    _tighten_permissions(target)
                else:
                    # Create owner-only before SQLite writes into it.
                    create_private_file(target)
            connection = sqlite3.connect(str(target), isolation_level=None)
        except (OSError, ValueError, sqlite3.Error) as exc:
            raise EnvironmentError_(f"cannot open {target}: {exc}", code="db_open") from exc
        connection.row_factory = sqlite3.Row
        store = cls(connection, target)
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            store._migrate()
            if str(target) != ":memory:":
                for sidecar in (Path(f"{target}-wal"), Path(f"{target}-shm")):
                    if sidecar.exists():
                        _tighten_permissions(sidecar)
        except sqlite3.Error as exc:
            connection.close()
            raise EnvironmentError_(f"cannot open {target}: {exc}", code="db_open") from exc
        except BaseException:
            # A refused schema must not leak the connection/descriptors.
            connection.close()
            raise
        return store

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    def _execute(self, sql: str) -> None:
        try:
            self._conn.execute(sql)
        except sqlite3.Error as exc:
            raise _transaction_error(exc) from exc

    def _rollback_quietly(self) -> None:
        if self._conn.in_transaction:
            with suppress(sqlite3.Error):
                self._conn.execute("ROLLBACK")

    def _migrate(self) -> None:
        self._conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        applied: set[int] = set()
        for row in self._conn.execute("SELECT version FROM schema_migrations"):
            # A hand-made table can hold text/floats/NULL; never coerce.
            if type(row[0]) is not int:
                raise EnvironmentError_("migration sequence is unreadable", code="db_schema")
            applied.add(row[0])
        expected = [version for version, _ in MIGRATIONS]
        if sorted(applied) != expected[: len(applied)]:
            # Applied migrations are always a prefix; gaps/unknowns refused.
            newer = bool(applied) and max(applied) > max(expected)
            message = "database schema is newer than this Kitward" if newer else "migration gap"
            raise EnvironmentError_(message, code="db_schema")
        originally_applied = set(applied)
        for version, script in MIGRATIONS:
            if version in applied and version < 11:
                # Founding migrations never re-run: a table missing from
                # a current database is corruption to report, not an
                # empty table to recreate.
                continue
            try:
                self._conn.execute("BEGIN IMMEDIATE")
                # From 11 on, statements run even for applied versions,
                # each guarded below: a database that took a branch
                # build whose migration 11 was a different feature than
                # main's 11 still gains main's tables, and re-adding a
                # column the branch already added is skipped, not an
                # error.
                if version in originally_applied:
                    self._refuse_lost_tables(version, script, originally_applied)
                for statement in _migration_statements(script):
                    self._run_migration_statement(statement)
                if version not in applied:
                    self._conn.execute(
                        "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                        (version, format_instant(utc_now())),
                    )
                self._conn.execute("COMMIT")
            except sqlite3.Error as exc:
                self._rollback_quietly()
                raise EnvironmentError_(f"migration {version}: {exc}", code="db_schema") from exc
            applied.add(version)

    def _refuse_lost_tables(self, version: int, script: str, originally_applied: set[int]) -> None:
        """A table an applied migration created must still be there.

        Recreating it empty would silently read as "paid 0". The one
        exception is a branch-build file: its recorded version 11 was
        a different feature, so none of main's tables for that version
        exist and no later version is recorded; those are gained, not
        lost. If a sibling table from the same migration survives, or
        a later migration is recorded, the missing table is corruption
        to name, not an empty table to recreate.
        """
        tables = [
            match.group(1)
            for statement in _migration_statements(script)
            if (
                match := re.match(
                    r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", " ".join(statement.split()), re.I
                )
            )
        ]
        existing = {
            row[0]
            for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing = [name for name in tables if name not in existing]
        if not missing:
            return
        sibling_survives = any(name in existing for name in tables)
        later_recorded = bool(originally_applied) and max(originally_applied) > version
        if sibling_survives or later_recorded:
            raise EnvironmentError_(
                f"database could not be read: table {missing[0]} is missing", code="db_schema"
            )

    def _run_migration_statement(self, statement: str) -> None:
        text = " ".join(statement.split())
        table = re.match(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)", text, re.I)
        if (
            table
            and self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table.group(1),)
            ).fetchone()
        ):
            return
        index = re.match(r"CREATE (?:UNIQUE )?INDEX (?:IF NOT EXISTS )?(\w+)", text, re.I)
        if (
            index
            and self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (index.group(1),)
            ).fetchone()
        ):
            return
        column = re.match(r"ALTER TABLE (\w+) ADD COLUMN (\w+)", text, re.I)
        if (
            column
            and not self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (column.group(1),)
            ).fetchone()
        ):
            raise EnvironmentError_(
                f"database could not be read: table {column.group(1)} is missing", code="db_schema"
            )
        if column and column.group(2) in {
            row[1] for row in self._conn.execute(f"PRAGMA table_info({column.group(1)})")
        }:
            return
        self._conn.execute(statement)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction; nested calls join under a savepoint, so a
        caught inner failure rolls back only the inner work."""
        if self._depth > 0:
            savepoint = f"kitward_sp_{self._depth}"
            self._execute(f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield self._conn
            except sqlite3.Error as exc:
                if self._conn.in_transaction:
                    with suppress(sqlite3.Error):
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise _transaction_error(exc) from exc
            except BaseException:
                if self._conn.in_transaction:
                    with suppress(sqlite3.Error):
                        self._conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                        self._conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                if self._conn.in_transaction:
                    self._execute(f"RELEASE SAVEPOINT {savepoint}")
            finally:
                self._depth -= 1
            return
        self._execute("BEGIN IMMEDIATE")
        self._depth = 1
        try:
            yield self._conn
        except sqlite3.Error as exc:
            # A write the database refuses mid-transaction -- a
            # read-only file on Windows, where the directory stays
            # writable so the open succeeded -- is the same typed
            # environment error as a refused BEGIN or COMMIT, never a
            # raw sqlite3 traceback for the user.
            self._rollback_quietly()
            raise _transaction_error(exc) from exc
        except BaseException:
            # Never let a rollback failure mask the original error.
            self._rollback_quietly()
            raise
        else:
            if self._conn.in_transaction:
                try:
                    self._conn.execute("COMMIT")
                except sqlite3.Error as exc:
                    self._rollback_quietly()
                    raise _transaction_error(exc) from exc
        finally:
            self._depth = 0

    def audit(
        self, actor: str, action: str, entity: str, entity_id: int | None, detail: str = ""
    ) -> None:
        """Record a mutation inside its write transaction; outside one it
        would autocommit detached from the mutation, so it is refused."""
        if self._depth == 0:
            raise ValidationError(
                "audit outside a write transaction", code="audit_outside_transaction"
            )
        valid_id = entity_id is None or (type(entity_id) is int and -(2**63) <= entity_id < 2**63)
        if not valid_id:
            raise ValidationError("entity_id must be a whole number", code="bad_int")
        if not isinstance(detail, str):
            raise ValidationError("detail must be text", code="bad_text")
        self._conn.execute(
            "INSERT INTO audit_log(actor, action, entity, entity_id, detail, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                require_actor(actor),
                require_text(action, field="action", max_length=200),
                require_text(entity, field="entity", max_length=200),
                entity_id,
                detail,
                format_instant(utc_now()),
            ),
        )

    def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        row = self._conn.execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self._conn.execute(sql, params).fetchall()]

    def integrity_check(self) -> str:
        row = self._conn.execute("PRAGMA integrity_check").fetchone()
        return str(row[0]) if row else "unknown"


def coded_row(
    store: Store,
    table: str,
    code: str,
    *,
    field: str,
    noun: str,
    columns: str = "*",
    clean: bool = True,
    exists_message: bool = False,
    message: str | None = None,
    error_code: str | None = None,
) -> dict[str, Any]:
    """One register row by code, refused by name when not registered.

    ``table`` and ``columns`` are fixed names chosen by the calling
    module, never caller input; the code is bound. ``exists_message``
    keeps the older ``"<noun> <code> does not exist"`` wording and
    its plain ``not_found`` code. ``message`` may name ``{code}`` and
    ``{field}``; ``error_code`` overrides the refusal code.
    """
    cleaned = require_code(code, field=field) if clean else code
    # ``table`` is a register name, or a caller's fixed SELECT ending
    # in its code predicate when the row needs joined columns.
    query = (
        table if table.startswith("SELECT ") else f"SELECT {columns} FROM {table} WHERE code = ?"  # noqa: S608
    )
    row = store.fetch_one(query, (cleaned,))
    if row is None:
        if message is not None:
            raise NotFoundError(
                message.format(code=cleaned, field=field),
                code=error_code or f"{noun}_not_found",
            )
        if exists_message:
            raise NotFoundError(f"{noun} {cleaned!r} does not exist", code="not_found")
        raise NotFoundError(f"no {noun} with code {cleaned!r}", code=f"{noun}_not_found")
    return row


def coded_id(
    store: Store,
    table: str,
    code: str,
    *,
    message: str | None = None,
    error_code: str | None = None,
    exists_message: bool = False,
) -> int:
    """Id of the register row carrying ``code``, refused when unknown.

    The one code-to-id lookup behind the customer/asset/depot/category
    checks: ``code`` arrives already cleaned by the caller, so the
    refusal wording and code stay exactly the caller's own. The noun
    and field follow the register table (``customers`` -> ``customer``
    / ``customer_code``).
    """
    noun = {"categories": "category"}.get(table, table.removesuffix("s"))
    row = coded_row(
        store,
        table,
        code,
        field=f"{noun}_code",
        noun=noun,
        columns="id",
        clean=False,
        exists_message=exists_message,
        message=message,
        error_code=error_code,
    )
    return int(row["id"])


def registered_code(
    store: Store,
    table: str,
    code: str,
    *,
    field: str,
    message: str | None = None,
    error_code: str | None = None,
) -> str:
    """Cleaned code, refused when no row in ``table`` carries it.

    ``table`` is a fixed name chosen by the calling report, never
    caller input; the code is bound. ``message`` may name ``{code}``
    and ``{field}``.
    """
    row = coded_row(
        store,
        table,
        code,
        field=field,
        noun=field.removesuffix("_code"),
        columns="code",
        message=message,
        error_code=error_code,
    )
    return str(row["code"])


def row_or_refuse(
    store: Store,
    query: str,
    params: tuple[Any, ...],
    message: str,
    *,
    error_code: str = "not_found",
) -> dict[str, Any]:
    """One row by the caller's fixed query, refused by name when absent."""
    row = store.fetch_one(query, params)
    if row is None:
        raise NotFoundError(message, code=error_code)
    return row


class _FetchAll(Protocol):
    def __call__(
        self, store: Store, sql: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]: ...


class _FetchOne(Protocol):
    def __call__(
        self, store: Store, sql: str, params: tuple[Any, ...] = ()
    ) -> dict[str, Any] | None: ...


def read_fetchers(
    refuse: Callable[[sqlite3.Error], EnvironmentError_],
) -> tuple[_FetchAll, _FetchOne]:
    """Fetch-all/fetch-one pair turning a read failure into ``refuse``.

    A register whose table cannot be read must refuse by its own
    name, never read as empty; the wording and code stay the calling
    module's own, this pair only owns the catching.
    """

    def fetch_all(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        try:
            return store.fetch_all(sql, params)
        except sqlite3.Error as exc:
            raise refuse(exc) from exc

    def fetch_one(store: Store, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        try:
            return store.fetch_one(sql, params)
        except sqlite3.Error as exc:
            raise refuse(exc) from exc

    return fetch_all, fetch_one
