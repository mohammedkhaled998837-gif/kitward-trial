"""Spare-parts stock issued to maintenance orders.

The workshop keeps filters, belts and batteries on a shelf; issuing a
part to a maintenance order deducts the shelf stock and adds the
part's cost, in exact cents, to that order's cost in the same
transaction. Issuing more than the shelf holds is refused whole, and
a part whose stock reaches its reorder level is flagged ``low_stock``
so the next order can be placed before the shelf is empty.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code, require_text

_MAX_QUANTITY = 1_000_000
_MAX_CENTS = 10**15


def _checked_int(value: int, *, field: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number", code="bad_int")
    if not minimum <= value <= maximum:
        raise ValidationError(f"{field} must be between {minimum} and {maximum}", code="bad_int")
    return value


def _read_failed(exc: Exception) -> EnvironmentError_:
    return EnvironmentError_(
        f"spare parts could not be read: {exc}", code="spare_parts_read_failed"
    )


def _part_row(row: dict[str, Any]) -> dict[str, Any]:
    try:
        stock = int(row["stock"])
        reorder_level = int(row["reorder_level"])
        unit_cost = int(row["unit_cost_cents"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _read_failed(exc) from exc
    if stock < 0 or reorder_level < 0 or unit_cost < 0:
        raise _read_failed(ValueError(f"part {row.get('code')!r} has negative stock or cost"))
    return {
        **row,
        "stock": stock,
        "reorder_level": reorder_level,
        "unit_cost_cents": unit_cost,
        "stock_value_cents": stock * unit_cost,
        "low_stock": stock <= reorder_level,
    }


def _fetch_part(store: Store, code: str) -> dict[str, Any]:
    try:
        row = store.fetch_one("SELECT * FROM spare_parts WHERE code = ?", (code,))
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc
    if row is None:
        raise NotFoundError(f"spare part {code!r} does not exist", code="not_found")
    return _part_row(row)


def add_spare_part(
    store: Store,
    actor: str,
    code: str,
    name: str,
    stock: int = 0,
    reorder_level: int = 0,
    unit_cost_cents: int = 0,
) -> dict[str, Any]:
    """Register a shelf part with its opening stock and unit cost."""
    actor = require_actor(actor)
    code = require_code(code)
    name = require_text(name, field="name", max_length=200)
    stock = _checked_int(stock, field="stock", minimum=0, maximum=_MAX_QUANTITY)
    reorder_level = _checked_int(
        reorder_level, field="reorder_level", minimum=0, maximum=_MAX_QUANTITY
    )
    unit_cost_cents = _checked_int(
        unit_cost_cents, field="unit_cost_cents", minimum=0, maximum=_MAX_CENTS
    )
    with store.transaction():
        existing = store.fetch_one("SELECT id FROM spare_parts WHERE code = ?", (code,))
        if existing is not None:
            raise ConflictError(f"spare part {code!r} already exists", code="duplicate_code")
        cursor = store.connection.execute(
            "INSERT INTO spare_parts(code, name, stock, reorder_level, unit_cost_cents, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (code, name, stock, reorder_level, unit_cost_cents, format_instant(utc_now())),
        )
        store.audit(
            actor,
            "spare_part.add",
            "spare_part",
            int(cursor.lastrowid or 0),
            f"{code} {name} stock {stock}",
        )
        return _fetch_part(store, code)


def list_spare_parts(store: Store, low_only: bool = False) -> list[dict[str, Any]]:
    """Shelf parts by code, optionally only those at reorder level."""
    try:
        rows = store.fetch_all("SELECT * FROM spare_parts ORDER BY code")
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc
    parts = [_part_row(row) for row in rows]
    return [part for part in parts if part["low_stock"]] if low_only else parts


def restock_spare_part(
    store: Store,
    actor: str,
    code: str,
    quantity: int,
    unit_cost_cents: int | None = None,
) -> dict[str, Any]:
    """Add delivered stock, optionally repricing the part's unit cost."""
    actor = require_actor(actor)
    code = require_code(code)
    quantity = _checked_int(quantity, field="quantity", minimum=1, maximum=_MAX_QUANTITY)
    if unit_cost_cents is not None:
        unit_cost_cents = _checked_int(
            unit_cost_cents, field="unit_cost_cents", minimum=0, maximum=_MAX_CENTS
        )
    with store.transaction():
        part = _fetch_part(store, code)
        new_stock = int(part["stock"]) + quantity
        if new_stock > _MAX_QUANTITY:
            raise ValidationError("stock would exceed the supported maximum", code="bad_int")
        new_cost = int(part["unit_cost_cents"]) if unit_cost_cents is None else unit_cost_cents
        store.connection.execute(
            "UPDATE spare_parts SET stock = ?, unit_cost_cents = ? WHERE id = ?",
            (new_stock, new_cost, part["id"]),
        )
        store.audit(
            actor,
            "spare_part.restock",
            "spare_part",
            int(part["id"]),
            f"{code} +{quantity} stock {new_stock}",
        )
        return _fetch_part(store, code)


def issue_spare_part(
    store: Store, actor: str, order_id: int, code: str, quantity: int
) -> dict[str, Any]:
    """Issue parts to a live maintenance order, costing the order.

    Stock deduction, the issue record and the order's cost increase
    land in one transaction; issuing beyond the shelf refuses whole
    and writes nothing.
    """
    actor = require_actor(actor)
    code = require_code(code)
    order_id = _checked_int(order_id, field="order_id", minimum=1, maximum=2**63 - 1)
    quantity = _checked_int(quantity, field="quantity", minimum=1, maximum=_MAX_QUANTITY)
    with store.transaction():
        try:
            order = store.fetch_one(
                "SELECT id, asset_id, status, cost_cents FROM maintenance_orders WHERE id = ?",
                (order_id,),
            )
        except sqlite3.Error as exc:
            raise _read_failed(exc) from exc
        if order is None:
            raise NotFoundError(f"maintenance order {order_id} does not exist", code="not_found")
        if order["status"] not in ("scheduled", "in_progress"):
            raise StateError(
                f"maintenance order {order_id} is {order['status']} and cannot take parts",
                code="bad_transition",
            )
        part = _fetch_part(store, code)
        stock = int(part["stock"])
        if quantity > stock:
            raise ConflictError(
                f"spare part {code!r} has {stock} in stock, cannot issue {quantity}",
                code="insufficient_stock",
            )
        unit_cost = int(part["unit_cost_cents"])
        total = quantity * unit_cost
        remaining = stock - quantity
        store.connection.execute(
            "UPDATE spare_parts SET stock = ? WHERE id = ?", (remaining, part["id"])
        )
        cursor = store.connection.execute(
            "INSERT INTO spare_part_issues(maintenance_order_id, spare_part_id, quantity, "
            "unit_cost_cents, total_cents, issued_by, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                order_id,
                part["id"],
                quantity,
                unit_cost,
                total,
                actor,
                format_instant(utc_now()),
            ),
        )
        store.connection.execute(
            "UPDATE maintenance_orders SET cost_cents = cost_cents + ? WHERE id = ?",
            (total, order_id),
        )
        store.audit(
            actor,
            "spare_part.issue",
            "maintenance_order",
            order_id,
            f"{quantity} x {code} total {total} stock {remaining}",
        )
        return {
            "id": int(cursor.lastrowid or 0),
            "maintenance_order_id": order_id,
            "spare_part_code": code,
            "quantity": quantity,
            "unit_cost_cents": unit_cost,
            "total_cents": total,
            "remaining_stock": remaining,
            "low_stock": remaining <= int(part["reorder_level"]),
            "order_cost_cents": int(order["cost_cents"]) + total,
            "issued_by": actor,
        }


def list_spare_part_issues(store: Store, order_id: int) -> list[dict[str, Any]]:
    """Parts issued to one maintenance order, in issue order."""
    order_id = _checked_int(order_id, field="order_id", minimum=1, maximum=2**63 - 1)
    try:
        order = store.fetch_one("SELECT id FROM maintenance_orders WHERE id = ?", (order_id,))
        if order is None:
            raise NotFoundError(f"maintenance order {order_id} does not exist", code="not_found")
        return store.fetch_all(
            "SELECT i.id, i.maintenance_order_id, p.code AS spare_part_code, i.quantity, "
            "i.unit_cost_cents, i.total_cents, i.issued_by, i.created_at "
            "FROM spare_part_issues i JOIN spare_parts p ON p.id = i.spare_part_id "
            "WHERE i.maintenance_order_id = ? ORDER BY i.id",
            (order_id,),
        )
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc
