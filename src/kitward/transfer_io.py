"""Export allowlisted tables as CSV or JSON.

Exports are allowlisted table by table; nothing reaches the output that is
not named here. Assets export their category and depot as codes rather
than internal ids, which is also the shape import accepts (see
``kitward.importing``), so the four registry tables (depots, customers,
categories, assets) round-trip.
"""

from __future__ import annotations

import io
import json
from typing import Any

from kitward.csv_rows import write_csv_row
from kitward.errors import ValidationError
from kitward.importing_parse import formula_like as _formula_like
from kitward.store import Store

# The export allowlist: table -> columns, in output order.
EXPORTABLE: dict[str, tuple[str, ...]] = {
    "depots": ("id", "code", "name", "address", "active", "created_at"),
    "customers": ("id", "code", "name", "contact", "credit_limit_cents", "blocked", "created_at"),
    "categories": ("id", "code", "name", "created_at"),
    "assets": (
        "id",
        "code",
        "name",
        "category_code",
        "depot_code",
        "serial",
        "daily_rate_cents",
        "hourly_rate_cents",
        "half_day_rate_cents",
        "minimum_hours",
        "deposit_cents",
        "replacement_cents",
        "meter_hours",
        "service_interval_hours",
        "last_service_meter",
        "status",
        "created_at",
    ),
    "kits": ("id", "code", "name", "created_at"),
    "reservations": (
        "id",
        "customer_id",
        "starts_at",
        "ends_at",
        "status",
        "quoted_cents",
        "deposit_cents",
        "note",
        "created_at",
    ),
    "rentals": (
        "id",
        "reservation_id",
        "checked_out_at",
        "due_at",
        "returned_at",
        "status",
        "deposit_held_cents",
        "created_at",
    ),
    "charges": ("id", "rental_id", "kind", "amount_cents", "note", "created_at"),
    "payments": (
        "id",
        "customer_id",
        "rental_id",
        "kind",
        "amount_cents",
        "method",
        "note",
        "created_at",
    ),
    "maintenance_orders": (
        "id",
        "asset_id",
        "kind",
        "starts_at",
        "ends_at",
        "status",
        "cost_cents",
        "meter_at_service",
        "note",
        "created_at",
    ),
    "inspections": ("id", "asset_id", "rental_id", "result", "damage_cents", "note", "created_at"),
    "transfers": (
        "id",
        "asset_id",
        "from_depot_id",
        "to_depot_id",
        "starts_at",
        "ends_at",
        "status",
        "note",
        "created_at",
    ),
    "audit_log": ("id", "actor", "action", "entity", "entity_id", "detail", "created_at"),
    "waitlist_entries": (
        "id",
        "customer_id",
        "asset_id",
        "starts_at",
        "ends_at",
        "status",
        "note",
        "created_at",
    ),
    "notifications": ("id", "customer_id", "kind", "message", "created_at", "read_at"),
    "consumables": (
        "id",
        "code",
        "name",
        "unit",
        "price_cents",
        "stock_qty",
        "active",
        "created_at",
    ),
    "consumable_sales": (
        "id",
        "consumable_id",
        "quantity",
        "unit_price_cents",
        "total_cents",
        "settlement",
        "customer_id",
        "rental_id",
        "charge_id",
        "method",
        "note",
        "created_at",
    ),
}

# Static queries, one per allowlisted table, columns in EXPORTABLE order.
_EXPORT_QUERIES: dict[str, str] = {
    "depots": "SELECT id, code, name, address, active, created_at FROM depots ORDER BY id",
    "customers": "SELECT id, code, name, contact, credit_limit_cents, blocked, created_at "
    "FROM customers ORDER BY id",
    "categories": "SELECT id, code, name, created_at FROM categories ORDER BY id",
    "assets": "SELECT a.id, a.code, a.name, c.code AS category_code, d.code AS depot_code, "
    "a.serial, a.daily_rate_cents, a.hourly_rate_cents, "
    "a.half_day_rate_cents, a.minimum_hours, a.deposit_cents, "
    "a.replacement_cents, "
    "a.meter_hours, a.service_interval_hours, a.last_service_meter, a.status, "
    "a.created_at FROM assets a "
    "JOIN categories c ON c.id = a.category_id "
    "JOIN depots d ON d.id = a.depot_id ORDER BY a.id",
    "kits": "SELECT id, code, name, created_at FROM kits ORDER BY id",
    "reservations": "SELECT id, customer_id, starts_at, ends_at, status, quoted_cents, "
    "deposit_cents, note, created_at FROM reservations ORDER BY id",
    "rentals": "SELECT id, reservation_id, checked_out_at, due_at, returned_at, status, "
    "deposit_held_cents, created_at FROM rentals ORDER BY id",
    "charges": "SELECT id, rental_id, kind, amount_cents, note, created_at FROM charges "
    "ORDER BY id",
    "payments": "SELECT id, customer_id, rental_id, kind, amount_cents, method, note, "
    "created_at FROM payments ORDER BY id",
    "maintenance_orders": "SELECT id, asset_id, kind, starts_at, ends_at, status, "
    "cost_cents, meter_at_service, note, created_at FROM maintenance_orders ORDER BY id",
    "inspections": "SELECT id, asset_id, rental_id, result, damage_cents, note, created_at "
    "FROM inspections ORDER BY id",
    "transfers": "SELECT id, asset_id, from_depot_id, to_depot_id, starts_at, ends_at, "
    "status, note, created_at FROM transfers ORDER BY id",
    "audit_log": "SELECT id, actor, action, entity, entity_id, detail, created_at "
    "FROM audit_log ORDER BY id",
    "waitlist_entries": "SELECT id, customer_id, asset_id, starts_at, ends_at, status, "
    "note, created_at FROM waitlist_entries ORDER BY id",
    "notifications": "SELECT id, customer_id, kind, message, created_at, read_at "
    "FROM notifications ORDER BY id",
    "consumables": "SELECT id, code, name, unit, price_cents, stock_qty, active, "
    "created_at FROM consumables ORDER BY id",
    "consumable_sales": "SELECT id, consumable_id, quantity, unit_price_cents, "
    "total_cents, settlement, customer_id, rental_id, charge_id, method, note, "
    "created_at FROM consumable_sales ORDER BY id",
}


def export_records(store: Store, table: str) -> list[dict[str, Any]]:
    """All rows of an allowlisted table, oldest first, as plain dicts."""
    query = _EXPORT_QUERIES.get(table) if isinstance(table, str) else None
    if query is None:
        # The rejected value is not rendered: it may be unhashable or an
        # integer with thousands of digits, and formatting either must
        # not turn a typed refusal into a crash.
        raise ValidationError(
            f"table cannot be exported; allowed: {', '.join(sorted(EXPORTABLE))}",
            code="unknown_table",
        )
    records = store.fetch_all(query)
    for record in records:
        for column, value in record.items():
            # Direct database writes can store a BLOB or a float in a
            # text or integer column; exporting either would crash the
            # JSON encoder raw or write a Python repr into the CSV, so
            # refuse typed instead of guessing a rendering.
            if value is not None and not isinstance(value, (str, int)):
                raise ValidationError(
                    f"stored {column} value cannot be exported; "
                    "the database holds a value of the wrong type",
                    code="bad_export",
                )
    return records


def _csv_safe(value: Any) -> Any:
    """Neutralise spreadsheet formula injection in a text cell.

    A cell whose first non-whitespace character is one of ``= + - @``
    (or which starts with a tab or carriage return) can be executed as
    a formula when the export is opened in a spreadsheet, so it is
    prefixed with an apostrophe, which spreadsheets display as a text
    marker. A stored value that already starts with apostrophes before
    a formula-like remainder is prefixed once more, so
    ``kitward.importing`` removing exactly one such prefix restores
    every stored value, including one that itself begins ``'=``.
    Numbers are not text and pass through untouched, so negative
    amounts stay machine-readable.
    """
    if (
        isinstance(value, str)
        and value
        and (_formula_like(value) or _formula_like(value.lstrip("'")))
    ):
        return "'" + value
    return value


def export_csv(store: Store, table: str) -> str:
    """The table as CSV text with a header row, even when it is empty."""
    records = export_records(store, table)
    buffer = io.StringIO()
    columns = list(EXPORTABLE[table])
    write_csv_row(buffer, columns)
    for record in records:
        write_csv_row(
            buffer,
            ["" if record[column] is None else _csv_safe(record[column]) for column in columns],
        )
    return buffer.getvalue()


def export_json(store: Store, table: str) -> str:
    """The table as a JSON array of objects, in export column order."""
    return json.dumps(export_records(store, table), indent=2, ensure_ascii=False) + "\n"
