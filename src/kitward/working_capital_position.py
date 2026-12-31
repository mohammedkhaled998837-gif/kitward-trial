"""Working capital position loading: events, snapshots, obligations."""

from __future__ import annotations

import calendar
from datetime import datetime
from typing import Any

from kitward.ledger_rows import is_deposit_refund, payment_balance_effect, tax_deltas
from kitward.store import Store
from kitward.timeparse import UTC as UTC
from kitward.timeparse import format_instant, parse_instant


class Position:
    """Per-customer balances and custody at one instant."""

    def __init__(self, customer_ids: list[int]) -> None:
        self.balance = {customer_id: 0 for customer_id in customer_ids}
        self.custody = {customer_id: 0 for customer_id in customer_ids}

    def figures(self) -> dict[str, int]:
        receivables = sum(max(value, 0) for value in self.balance.values())
        credit = sum(max(-value, 0) for value in self.balance.values())
        custody_held = sum(max(value, 0) for value in self.custody.values())
        over_refunded = sum(max(-value, 0) for value in self.custody.values())
        assets = receivables + over_refunded
        liabilities = credit + custody_held
        return {
            "receivables_cents": receivables,
            "customer_credit_cents": credit,
            "net_receivables_cents": receivables - credit,
            "deposit_custody_held_cents": custody_held,
            "deposit_over_refunded_cents": over_refunded,
            "net_deposit_custody_cents": custody_held - over_refunded,
            "current_assets_cents": assets,
            "current_liabilities_cents": liabilities,
            "net_working_capital_cents": assets - liabilities,
        }


def events(store: Store, as_of: datetime) -> list[tuple[datetime, int, str, int]]:
    """Balance/custody movements at or before ``as_of``, time ordered.

    Each event is ``(instant, customer_id, kind, cents)`` where kind
    is ``balance`` or ``custody`` and cents is signed.
    """
    bound = format_instant(as_of)
    movements: list[tuple[datetime, int, str, int]] = []

    def add(at: object, customer_id: object, kind: str, cents: object) -> None:
        instant = parse_instant(str(at), field="created_at")
        movements.append((instant, int(str(customer_id)), kind, int(str(cents))))

    # Charges plus the frozen-rate tax they carry, as tax events at
    # each charge: cumulative tax per rental, so a snapshot between
    # charges carries exactly the tax of the charges it has seen.
    charge_rows = store.fetch_all(
        "SELECT r.customer_id, c.rental_id, c.amount_cents, c.taxable, c.created_at "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id WHERE c.created_at <= ? "
        "ORDER BY c.created_at, c.id",
        (bound,),
    )
    for row, delta in tax_deltas(store, charge_rows):
        add(row["created_at"], row["customer_id"], "balance", row["amount_cents"])
        if delta:
            add(row["created_at"], row["customer_id"], "balance", delta)
    for row in store.fetch_all(
        "SELECT customer_id, total_cents, created_at FROM consumable_sales "
        "WHERE settlement = 'account' AND charge_id IS NULL AND created_at <= ?",
        (bound,),
    ):
        add(row["created_at"], row["customer_id"], "balance", row["total_cents"])
    for row in store.fetch_all(
        "SELECT customer_id, kind, amount_cents, note, created_at "
        "FROM payments WHERE created_at <= ?",
        (bound,),
    ):
        kind, amount = str(row["kind"]), int(row["amount_cents"])
        if kind == "deposit":
            continue
        if kind == "refund" and is_deposit_refund(row["note"]):
            add(row["created_at"], row["customer_id"], "custody", -amount)
        else:
            effect = payment_balance_effect(kind, row["note"], amount)
            add(row["created_at"], row["customer_id"], "balance", effect)
    for row in store.fetch_all(
        "SELECT r.customer_id, rt.deposit_held_cents, rt.checked_out_at "
        "FROM rentals rt JOIN reservations r ON r.id = rt.reservation_id "
        "WHERE rt.deposit_held_cents > 0 AND rt.checked_out_at <= ?",
        (bound,),
    ):
        add(row["checked_out_at"], row["customer_id"], "custody", row["deposit_held_cents"])
    movements.sort(key=lambda event: event[0])
    return movements


def month_ends(as_of: datetime, months: int) -> list[datetime]:
    """The last ``months`` month-end instants at or before ``as_of``."""
    ends: list[datetime] = []
    year, month = as_of.year, as_of.month
    while len(ends) < months:
        last_day = calendar.monthrange(year, month)[1]
        end = datetime(year, month, last_day, 23, 59, 59, tzinfo=UTC)
        if end <= as_of:
            ends.append(end)
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    ends.reverse()
    return ends


def purchase_obligations(store: Store, as_of: datetime) -> dict[str, Any]:
    bound = format_instant(as_of)
    received = unreceived = 0
    counts = {"open": 0, "received": 0, "draft": 0, "cancelled": 0, "undated": 0}
    by_vendor: dict[str, dict[str, Any]] = {}
    rows = store.fetch_all(
        "SELECT po.id AS po_id, po.status, po.ordered_at, v.code AS vendor_code, "
        "v.name AS vendor_name, l.quantity, l.received_quantity, l.unit_cost_cents "
        "FROM purchase_orders po JOIN vendors v ON v.id = po.vendor_id "
        "JOIN purchase_order_lines l ON l.po_id = po.id ORDER BY po.id, l.id"
    )
    seen: set[int] = set()
    for row in rows:
        status = str(row["status"])
        po_id = int(row["po_id"])
        first = po_id not in seen
        seen.add(po_id)
        if status in ("draft", "cancelled"):
            counts[status] += 1 if first else 0
            continue
        ordered_at = row["ordered_at"]
        if ordered_at is None:
            counts["undated"] += 1 if first else 0
            continue
        if str(ordered_at) > bound:
            continue
        quantity = int(row["quantity"])
        received_qty = int(row["received_quantity"])
        unit = int(row["unit_cost_cents"])
        line_received = received_qty * unit
        line_unreceived = (quantity - received_qty) * unit
        received += line_received
        unreceived += line_unreceived
        if first:
            counts["received" if status == "received" else "open"] += 1
        vendor = by_vendor.setdefault(
            str(row["vendor_code"]),
            {
                "vendor_code": row["vendor_code"],
                "vendor_name": row["vendor_name"],
                "received_cents": 0,
                "unreceived_cents": 0,
                "order_ids": set(),
            },
        )
        vendor["received_cents"] += line_received
        vendor["unreceived_cents"] += line_unreceived
        vendor["order_ids"].add(po_id)
    vendors = [
        {
            "vendor_code": vendor["vendor_code"],
            "vendor_name": vendor["vendor_name"],
            "received_cents": vendor["received_cents"],
            "unreceived_cents": vendor["unreceived_cents"],
            "total_cents": vendor["received_cents"] + vendor["unreceived_cents"],
            "order_count": len(vendor["order_ids"]),
        }
        for vendor in by_vendor.values()
    ]
    vendors.sort(key=lambda vendor: (-vendor["total_cents"], vendor["vendor_code"]))
    return {
        "received_cents": received,
        "unreceived_commitments_cents": unreceived,
        "total_cents": received + unreceived,
        "open_order_count": counts["open"],
        "received_order_count": counts["received"],
        "draft_order_count": counts["draft"],
        "cancelled_order_count": counts["cancelled"],
        "undated_order_count": counts["undated"],
        "by_vendor": vendors,
    }
