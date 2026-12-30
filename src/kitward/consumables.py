"""Counter sale of consumables: stocked items sold beside the rental.

Blades, cutting discs, gloves and fuel sell over the counter every
day. A consumable is a stocked item with a shelf price; a sale takes
stock down in the same transaction that records it, and selling past
the stock on hand is refused whole, never partly.

Settlement is ``cash`` (paid at the counter, method recorded, no
customer needed) or ``account`` (owed by a named customer). An
account sale tied to a rental posts an ordinary ``other`` charge on
that rental, so the invoice and rental statement carry it; an
account sale with no rental is a receivable in its own right and is
counted by the customer balance and statement alongside charges.
Either way the money is counted exactly once: sales carrying a
``charge_id`` are already in the charge total and are never added
again. Prices are snapshotted on the sale row, so a later price
change never reprices a past sale. Money is integer cents; the CLI
renders ``75`` as ``75.00``.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, StateError
from kitward.ledger_rows import (
    balance_for_customer_id,
    checked_amount,
    customer_row,
    insert_charge,
    rental_row,
)
from kitward.money import format_money
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import (
    bounded_whole,
    checked_choice,
    checked_optional_text,
    require_actor,
    require_code,
    require_text,
)

SETTLEMENTS = ("cash", "account")
_MAX_QTY = 1_000_000


def _read_failed(exc: sqlite3.Error) -> EnvironmentError_:
    return EnvironmentError_(
        f"consumables could not be read: {exc}; this is not an empty shelf",
        code="consumable_read_failed",
    )


def _fetch_all(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(sql, params)
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc


def _fetch_one(store: Store, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    try:
        return store.fetch_one(sql, params)
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc


def _checked_row(row: dict[str, Any]) -> dict[str, Any]:
    """A stored consumable row, refusing corrupt values instead of guessing."""
    for field in ("code", "name", "unit", "created_at"):
        if not isinstance(row[field], str):
            raise EnvironmentError_(
                f"stored consumable {field} is unreadable; this is not an empty shelf",
                code="consumable_read_failed",
            )
    for field in ("id", "price_cents", "stock_qty", "active"):
        if type(row[field]) is not int:
            raise EnvironmentError_(
                f"stored consumable {field} is unreadable; this is not an empty shelf",
                code="consumable_read_failed",
            )
    return {
        "id": row["id"],
        "code": row["code"],
        "name": row["name"],
        "unit": row["unit"],
        "price_cents": row["price_cents"],
        "stock_qty": row["stock_qty"],
        "active": bool(row["active"]),
        "created_at": row["created_at"],
    }


def _item_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="consumable code")
    row = _fetch_one(store, "SELECT * FROM consumables WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no consumable with code {cleaned!r}", code="not_found")
    return _checked_row(row)


def add_consumable(
    store: Store,
    actor: str,
    code: str,
    name: str,
    *,
    price_cents: int,
    stock_qty: int = 0,
    unit: str = "each",
) -> dict[str, Any]:
    """Register one stocked counter item at its shelf price."""
    actor = require_actor(actor)
    cleaned = require_code(code, field="consumable code")
    name = require_text(name, field="name")
    unit = require_text(unit, field="unit", max_length=40)
    price_cents = checked_amount(price_cents, field="price_cents", minimum=0)
    stock_qty = bounded_whole(stock_qty, field="stock_qty", minimum=0, maximum=_MAX_QTY)
    with store.transaction():
        if _fetch_one(store, "SELECT id FROM consumables WHERE code = ?", (cleaned,)):
            raise ConflictError(f"consumable {cleaned!r} already exists", code="duplicate_code")
        cursor = store.connection.execute(
            "INSERT INTO consumables(code, name, unit, price_cents, stock_qty, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cleaned, name, unit, price_cents, stock_qty, format_instant(utc_now())),
        )
        item_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "consumable.add",
            "consumable",
            item_id,
            f"{cleaned} price {format_money(price_cents)} stock {stock_qty}",
        )
    return _item_row(store, cleaned)


def list_consumables(store: Store, *, include_inactive: bool = False) -> list[dict[str, Any]]:
    rows = _fetch_all(store, "SELECT * FROM consumables ORDER BY code")
    items = [_checked_row(row) for row in rows]
    return items if include_inactive else [item for item in items if item["active"]]


def show_consumable(store: Store, code: str) -> dict[str, Any]:
    return _item_row(store, code)


def restock(store: Store, actor: str, code: str, quantity: int) -> dict[str, Any]:
    """Add stock to one item; the audit row is the delivery note."""
    actor = require_actor(actor)
    quantity = bounded_whole(quantity, field="quantity", minimum=1, maximum=_MAX_QTY)
    with store.transaction():
        item = _item_row(store, code)
        store.connection.execute(
            "UPDATE consumables SET stock_qty = stock_qty + ? WHERE id = ?",
            (quantity, item["id"]),
        )
        store.audit(
            actor,
            "consumable.restock",
            "consumable",
            int(item["id"]),
            f"{item['code']} +{quantity} -> {int(item['stock_qty']) + quantity}",
        )
    return _item_row(store, str(item["code"]))


def sell_consumable(
    store: Store,
    actor: str,
    code: str,
    quantity: int = 1,
    *,
    settlement: str = "cash",
    customer_code: str | None = None,
    rental_id: int | None = None,
    method: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Sell ``quantity`` of one item, taking stock down atomically.

    Cash needs no customer. Account needs one, refuses a blocked
    customer and a sale that would pass the customer's credit limit
    (a limit of zero means no limit recorded, as at checkout), and
    posts an ``other`` charge when a rental of that customer is
    named. Selling past stock refuses whole and writes nothing.
    """
    actor = require_actor(actor)
    quantity = bounded_whole(quantity, field="quantity", minimum=1, maximum=_MAX_QTY)
    settlement = checked_choice(settlement, SETTLEMENTS, field="settlement")
    method = checked_optional_text(method, field="method", max_length=60)
    note = checked_optional_text(note, field="note")
    if settlement == "cash" and not method:
        method = "cash"
    if settlement == "account" and customer_code is None and rental_id is None:
        raise StateError(
            "an account sale needs a customer (or their rental) to owe it",
            code="customer_required",
        )
    with store.transaction():
        item = _item_row(store, code)
        if not item["active"]:
            raise StateError(f"consumable {item['code']!r} is inactive", code="inactive")
        if quantity > int(item["stock_qty"]):
            raise ConflictError(
                f"only {item['stock_qty']} of {item['code']!r} in stock, cannot sell {quantity}",
                code="insufficient_stock",
            )
        customer: dict[str, Any] | None = None
        rental: dict[str, Any] | None = None
        if rental_id is not None:
            rental = rental_row(store, rental_id)
            if customer_code is not None and rental["customer_code"] != require_code(
                customer_code, field="customer_code"
            ):
                raise ConflictError(
                    f"rental {rental_id} belongs to customer "
                    f"{rental['customer_code']!r}, not {customer_code!r}",
                    code="rental_customer_mismatch",
                )
            customer = customer_row(store, str(rental["customer_code"]))
        elif customer_code is not None:
            customer = customer_row(store, customer_code)
        unit_price = int(item["price_cents"])
        total = checked_amount(quantity * unit_price, field="total_cents", minimum=0)
        if settlement == "account":
            assert customer is not None  # required above, or via the rental
            if customer["blocked"]:
                raise StateError(
                    f"customer {customer['code']!r} is blocked; cash only",
                    code="customer_blocked",
                )
            limit = int(customer["credit_limit_cents"])
            if limit > 0:
                owed = balance_for_customer_id(store, int(customer["id"]))
                if owed + total > limit:
                    raise ConflictError(
                        f"sale of {format_money(total)} would take customer "
                        f"{customer['code']!r} to {format_money(owed + total)}, "
                        f"over the credit limit of {format_money(limit)}",
                        code="credit_limit",
                    )
        cursor = store.connection.execute(
            "UPDATE consumables SET stock_qty = stock_qty - ? WHERE id = ? AND stock_qty >= ?",
            (quantity, item["id"], quantity),
        )
        if cursor.rowcount != 1:  # pragma: no cover - checked above in this transaction
            raise ConflictError(
                f"only {item['stock_qty']} of {item['code']!r} in stock",
                code="insufficient_stock",
            )
        charge_id: int | None = None
        if settlement == "account" and rental is not None:
            charge_note = f"consumable {item['code']} x{quantity}"
            if note:
                charge_note = f"{charge_note}: {note}"
            charge = insert_charge(store, int(rental["id"]), "other", total, charge_note)
            charge_id = int(charge["id"])
        cursor = store.connection.execute(
            "INSERT INTO consumable_sales(consumable_id, quantity, unit_price_cents, "
            "total_cents, settlement, customer_id, rental_id, charge_id, method, note, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["id"],
                quantity,
                unit_price,
                total,
                settlement,
                int(customer["id"]) if customer is not None else None,
                int(rental["id"]) if rental is not None else None,
                charge_id,
                method,
                note,
                format_instant(utc_now()),
            ),
        )
        sale_id = int(cursor.lastrowid or 0)
        store.audit(
            actor,
            "consumable.sell",
            "consumable_sale",
            sale_id,
            f"{item['code']} x{quantity} {format_money(total)} {settlement}",
        )
        remaining = int(item["stock_qty"]) - quantity
    return {
        "id": sale_id,
        "code": item["code"],
        "name": item["name"],
        "quantity": quantity,
        "unit_price_cents": unit_price,
        "total_cents": total,
        "settlement": settlement,
        "customer_code": customer["code"] if customer is not None else None,
        "rental_id": int(rental["id"]) if rental is not None else None,
        "charge_id": charge_id,
        "method": method,
        "stock_qty": remaining,
    }


def list_sales(
    store: Store, *, code: str | None = None, customer_code: str | None = None, limit: int = 100
) -> list[dict[str, Any]]:
    """Recent sales, newest last; unknown filters are refused, not empty."""
    limit = bounded_whole(limit, field="limit", minimum=1, maximum=1000)
    item_id = int(_item_row(store, code)["id"]) if code is not None else None
    customer_id = (
        int(customer_row(store, customer_code)["id"]) if customer_code is not None else None
    )
    rows = _fetch_all(
        store,
        "SELECT s.id, c.code AS code, c.name AS name, s.quantity, "
        "s.unit_price_cents, s.total_cents, s.settlement, "
        "cu.code AS customer_code, s.rental_id, s.charge_id, s.method, "
        "s.note, s.created_at FROM consumable_sales s "
        "JOIN consumables c ON c.id = s.consumable_id "
        "LEFT JOIN customers cu ON cu.id = s.customer_id "
        "WHERE (? IS NULL OR s.consumable_id = ?) "
        "AND (? IS NULL OR s.customer_id = ?) "
        "ORDER BY s.id DESC LIMIT ?",
        (item_id, item_id, customer_id, customer_id, limit),
    )
    return list(reversed(rows))
