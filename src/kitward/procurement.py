"""Procurement: purchase orders against vendors.

Vendors themselves live in :mod:`kitward.vendors`; receiving goods
against an order lives in :mod:`kitward.receiving`.

An order moves ``draft -> placed -> partially_received -> received`` and
can be cancelled only before any goods arrive. Receiving is where
procurement meets the registry: every unit received becomes a real asset,
``available`` at the receiving depot in the line's category, so a receipt
names each new asset with its code, daily rate and deposit. Replacement
value defaults to the line's unit cost -- what was actually paid.

Money is integer cents. ``total_cents`` is the ordered value,
``received_cents`` the value received at unit cost, and
``outstanding_cents`` the value still to arrive; drafts commit nothing
and cancelled orders never arrive, so both report zero outstanding.
Committed spend counts placed, partially received and received orders.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.procurement_checks import checked_int as _checked_int
from kitward.procurement_checks import checked_lines as _checked_lines
from kitward.procurement_checks import checked_optional_text as _checked_optional_text
from kitward.procurement_checks import checked_po_id as _checked_po_id
from kitward.procurement_checks import fields as _fields
from kitward.procurement_checks import now as _now
from kitward.procurement_checks import require_aware as _require_aware
from kitward.procurement_queries import (
    PURCHASE_ORDER_STATUSES,
    get_purchase_order,
    list_purchase_orders,
    purchase_order_summary,
)
from kitward.procurement_queries import order_dict as _order_dict
from kitward.procurement_queries import order_row as _order_row
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor
from kitward.vendors import _vendor_row

__all__ = [
    "PURCHASE_ORDER_STATUSES",
    "_checked_int",
    "_checked_po_id",
    "_fields",
    "_now",
    "_order_dict",
    "_order_row",
    "cancel_purchase_order",
    "create_purchase_order",
    "get_purchase_order",
    "list_purchase_orders",
    "place_purchase_order",
    "purchase_order_summary",
]


def create_purchase_order(
    store: Store,
    actor: str,
    vendor_code: str,
    lines: Sequence[Mapping[str, Any]],
    expected_at: datetime | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Draft an order against an active vendor; a draft commits no spend.

    Each line maps ``category_code``, ``description``, ``quantity`` and
    ``unit_cost_cents``. Goods cannot be received until the order is placed.
    """
    actor = require_actor(actor)
    checked = _checked_lines(lines)
    expected = None
    if expected_at is not None:
        expected = format_instant(_require_aware(expected_at, field="expected_at"))
    cleaned_note = _checked_optional_text(note, field="note")
    with store.transaction() as conn:
        vendor = _vendor_row(store, vendor_code)
        if not vendor["active"]:
            raise StateError(
                f"vendor {vendor['code']!r} is inactive and cannot take new orders",
                code="vendor_inactive",
            )
        category_ids = []
        for line in checked:
            category = store.fetch_one(
                "SELECT id FROM categories WHERE code = ?", (line.category_code,)
            )
            if category is None:
                raise NotFoundError(
                    f"no category with code {line.category_code!r}", code="category_not_found"
                )
            category_ids.append(int(category["id"]))
        cursor = conn.execute(
            "INSERT INTO purchase_orders(vendor_id, status, ordered_at, expected_at, note, "
            "created_at) VALUES (?, 'draft', NULL, ?, ?, ?)",
            (vendor["id"], expected, cleaned_note, _now()),
        )
        po_id = int(cursor.lastrowid or 0)
        for line, category_id in zip(checked, category_ids, strict=True):
            conn.execute(
                "INSERT INTO purchase_order_lines(po_id, category_id, description, quantity, "
                "unit_cost_cents, received_quantity) VALUES (?, ?, ?, ?, ?, 0)",
                (po_id, category_id, line.description, line.quantity, line.unit_cost_cents),
            )
        total = sum(line.quantity * line.unit_cost_cents for line in checked)
        store.audit(
            actor,
            "purchase_order.create",
            "purchase_order",
            po_id,
            f"vendor {vendor['code']} {len(checked)} lines total {total}",
        )
        return _order_dict(store, _order_row(store, po_id))


def place_purchase_order(
    store: Store, actor: str, po_id: int, ordered_at: datetime | None = None
) -> dict[str, Any]:
    """Place a draft order: ``draft`` to ``placed``.

    ``ordered_at`` defaults to now. With no expected date on the order,
    the vendor's lead time supplies one.
    """
    actor = require_actor(actor)
    po_id = _checked_po_id(po_id)
    ordered = utc_now() if ordered_at is None else _require_aware(ordered_at, field="ordered_at")
    with store.transaction() as conn:
        order = _order_row(store, po_id)
        vendor = _vendor_row(store, str(order["vendor_code"]))
        if not vendor["active"]:
            raise StateError(
                f"vendor {vendor['code']!r} is inactive and cannot take new orders; "
                "placing this draft would commit new spend",
                code="vendor_inactive",
            )
        if order["status"] != "draft":
            raise StateError(
                f"purchase order {po_id} is {order['status']} and cannot be placed; "
                "only a draft order can",
                code="bad_transition",
            )
        expected = order["expected_at"]
        if expected is not None and str(expected) < format_instant(ordered):
            raise ValidationError(
                "expected_at is before ordered_at; goods cannot be due before they are ordered",
                code="bad_time",
            )
        if expected is None:
            lead = int(vendor["lead_time_days"])
            if lead > 0:
                try:
                    expected = format_instant(ordered + timedelta(days=lead))
                except OverflowError as exc:
                    raise ValidationError(
                        "ordered_at plus the vendor lead time is out of range", code="bad_time"
                    ) from exc
        conn.execute(
            "UPDATE purchase_orders SET status = 'placed', ordered_at = ?, expected_at = ? "
            "WHERE id = ?",
            (format_instant(ordered), expected, po_id),
        )
        detail = f"vendor {order['vendor_code']} ordered {format_instant(ordered)}"
        store.audit(
            actor,
            "purchase_order.place",
            "purchase_order",
            po_id,
            detail + (f" expected {expected}" if expected else ""),
        )
        return _order_dict(store, _order_row(store, po_id))


def cancel_purchase_order(store: Store, actor: str, po_id: int, reason: str = "") -> dict[str, Any]:
    """Cancel a draft or placed order that has received nothing.

    Once goods have arrived the order is history, not a plan. The reason,
    when given, is appended to the note.
    """
    actor = require_actor(actor)
    po_id = _checked_po_id(po_id)
    cleaned_reason = _checked_optional_text(reason, field="reason")
    with store.transaction() as conn:
        order = _order_row(store, po_id)
        received = store.fetch_one(
            "SELECT COALESCE(SUM(received_quantity), 0) AS received "
            "FROM purchase_order_lines WHERE po_id = ?",
            (po_id,),
        )
        if order["status"] not in ("draft", "placed") or (
            received is not None and int(received["received"]) > 0
        ):
            raise StateError(
                f"purchase order {po_id} is {order['status']} and cannot be cancelled; "
                "only a draft or placed order with nothing received can",
                code="bad_transition",
            )
        note = str(order["note"])
        if cleaned_reason:
            note = (
                f"{note} (cancelled: {cleaned_reason})" if note else f"cancelled: {cleaned_reason}"
            )
        conn.execute(
            "UPDATE purchase_orders SET status = 'cancelled', note = ? WHERE id = ?", (note, po_id)
        )
        store.audit(
            actor,
            "purchase_order.cancel",
            "purchase_order",
            po_id,
            f"vendor {order['vendor_code']}"
            + (f" reason {cleaned_reason}" if cleaned_reason else ""),
        )
        return _order_dict(store, _order_row(store, po_id))
