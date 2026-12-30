"""Purchase-order read queries: one order, lists and the summary.

The lifecycle transitions live in :mod:`kitward.procurement`; this
module only reads. Money is integer cents throughout.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.procurement_checks import checked_po_id as _checked_po_id
from kitward.store import Store
from kitward.vendors import _vendor_row

PURCHASE_ORDER_STATUSES = ("draft", "placed", "partially_received", "received", "cancelled")
COMMITTED = ("placed", "partially_received", "received")

ORDER_SELECT = (
    "SELECT po.*, v.code AS vendor_code, v.name AS vendor_name "
    "FROM purchase_orders po JOIN vendors v ON v.id = po.vendor_id "
)


def order_row(store: Store, po_id: int) -> dict[str, Any]:
    row = store.fetch_one(ORDER_SELECT + "WHERE po.id = ?", (po_id,))
    if row is None:
        raise NotFoundError(f"purchase order {po_id} does not exist", code="not_found")
    return row


def order_dict(store: Store, row: dict[str, Any]) -> dict[str, Any]:
    """An order with its lines and exact-cent totals."""
    lines = store.fetch_all(
        "SELECT pol.*, c.code AS category_code FROM purchase_order_lines pol "
        "JOIN categories c ON c.id = pol.category_id WHERE pol.po_id = ? ORDER BY pol.id",
        (row["id"],),
    )
    total = received = 0
    for line in lines:
        line["line_total_cents"] = int(line["quantity"]) * int(line["unit_cost_cents"])
        line["received_cents"] = int(line["received_quantity"]) * int(line["unit_cost_cents"])
        line["outstanding_quantity"] = int(line["quantity"]) - int(line["received_quantity"])
        total += int(line["line_total_cents"])
        received += int(line["received_cents"])
    outstanding = total - received if row["status"] in ("placed", "partially_received") else 0
    return {
        **row,
        "lines": lines,
        "total_cents": total,
        "received_cents": received,
        "outstanding_cents": outstanding,
    }


def get_purchase_order(store: Store, po_id: int) -> dict[str, Any]:
    """One order with lines and totals, or ``not_found``."""
    return order_dict(store, order_row(store, _checked_po_id(po_id)))


def list_purchase_orders(
    store: Store, vendor_code: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """Orders in creation order, optionally filtered, each with totals."""
    clauses: list[str] = []
    params: list[Any] = []
    if vendor_code is not None:
        clauses.append("po.vendor_id = ?")
        params.append(_vendor_row(store, vendor_code)["id"])
    if status is not None:
        # Checked by hand, not require_choice: its message renders the
        # value, which crashes on an integer with thousands of digits.
        if status not in PURCHASE_ORDER_STATUSES:
            raise ValidationError(
                f"status must be one of {', '.join(PURCHASE_ORDER_STATUSES)}", code="bad_choice"
            )
        clauses.append("po.status = ?")
        params.append(status)
    sql = ORDER_SELECT + ("WHERE " + " AND ".join(clauses) + " " if clauses else "")
    return [
        order_dict(store, row) for row in store.fetch_all(sql + "ORDER BY po.id", tuple(params))
    ]


def purchase_order_summary(store: Store) -> dict[str, Any]:
    """Counts and spend by status and vendor, exact cents throughout.

    ``by_status`` is zero-filled; ``by_vendor`` lists vendors with orders.
    """
    by_status = {
        status: {"count": 0, "total_cents": 0, "received_cents": 0, "outstanding_cents": 0}
        for status in PURCHASE_ORDER_STATUSES
    }
    vendors: dict[str, dict[str, Any]] = {}
    for order in list_purchase_orders(store):
        entry = by_status[str(order["status"])]
        entry["count"] += 1
        entry["total_cents"] += int(order["total_cents"])
        entry["received_cents"] += int(order["received_cents"])
        entry["outstanding_cents"] += int(order["outstanding_cents"])
        vendor = vendors.setdefault(
            str(order["vendor_code"]),
            {
                "vendor_code": str(order["vendor_code"]),
                "orders": 0,
                "committed_cents": 0,
                "received_cents": 0,
                "outstanding_cents": 0,
            },
        )
        vendor["orders"] += 1
        if order["status"] in COMMITTED:
            vendor["committed_cents"] += int(order["total_cents"])
        vendor["received_cents"] += int(order["received_cents"])
        vendor["outstanding_cents"] += int(order["outstanding_cents"])
    return {
        "by_status": by_status,
        "by_vendor": [vendors[code] for code in sorted(vendors)],
        "total_orders": sum(entry["count"] for entry in by_status.values()),
        "committed_cents": sum(by_status[status]["total_cents"] for status in COMMITTED),
        "received_cents": sum(entry["received_cents"] for entry in by_status.values()),
        "outstanding_cents": sum(entry["outstanding_cents"] for entry in by_status.values()),
    }
