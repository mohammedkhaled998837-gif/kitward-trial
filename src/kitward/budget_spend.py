"""Spend loading for the depot monthly budget report.

Maintenance spend counts ``done`` orders starting in the month,
attributed to the asset's current depot; work scheduled or in
progress starting in the month is committed cost beside it, not
spend yet. Procurement spend is recognised when an order is placed,
at quantity times unit cost per line, and attributed following the
goods: units already received belong to the current depot of the
asset each unit became, identified through the ``asset.create``
audit row receiving writes, while units not yet received and
received units whose audit row cannot be matched stay unattributed
so attributed plus unattributed reconciles to the ordered total.
"""

from __future__ import annotations

import re

from kitward.store import Store

# Purchase-order statuses that commit spend; drafts and cancellations do not.
COMMITTED_ORDER_STATUSES = ("placed", "partially_received", "received")
# Maintenance statuses booked but not yet spend.
COMMITTED_MAINTENANCE_STATUSES = ("scheduled", "in_progress")

# The audit detail receiving writes for each asset a receipt creates.
_RECEIVED_ASSET = re.compile(r"^\S+ at \S+ from purchase order (\d+) line (\d+)$")


def maintenance_spend(
    store: Store, start: str, end: str
) -> tuple[dict[int, int], dict[int, int], dict[int, int]]:
    """Done spend, committed cost and done counts per depot id."""
    rows = store.fetch_all(
        "SELECT a.depot_id AS depot_id, mo.status AS status, "
        "SUM(mo.cost_cents) AS cost_cents, COUNT(*) AS n "
        "FROM maintenance_orders mo JOIN assets a ON a.id = mo.asset_id "
        "WHERE mo.starts_at >= ? AND mo.starts_at < ? "
        "AND mo.status IN ('done', 'scheduled', 'in_progress') "
        "GROUP BY a.depot_id, mo.status",
        (start, end),
    )
    spend: dict[int, int] = {}
    committed: dict[int, int] = {}
    counts: dict[int, int] = {}
    for row in rows:
        depot_id = int(row["depot_id"])
        if row["status"] == "done":
            spend[depot_id] = int(row["cost_cents"])
            counts[depot_id] = int(row["n"])
        else:
            committed[depot_id] = committed.get(depot_id, 0) + int(row["cost_cents"])
    return spend, committed, counts


def procurement_spend(
    store: Store, start: str, end: str
) -> tuple[dict[int, int], dict[int, int], int, int]:
    """Attributed spend and order counts per depot, plus unattributed.

    Returns ``(spend_by_depot, orders_by_depot, unattributed_cents,
    ordered_cents)``. Received units follow their asset's current
    depot through the receiving audit row; everything else ordered in
    the month is unattributed, so the two always sum to the ordered
    total.
    """
    lines = store.fetch_all(
        "SELECT po.id AS po_id, line.id AS line_id, line.quantity AS quantity, "
        "line.received_quantity AS received_quantity, "
        "line.unit_cost_cents AS unit_cost_cents "
        "FROM purchase_orders po "
        "JOIN purchase_order_lines line ON line.po_id = po.id "
        "WHERE po.status IN (?, ?, ?) AND po.ordered_at >= ? AND po.ordered_at < ?",
        (*COMMITTED_ORDER_STATUSES, start, end),
    )
    if not lines:
        return {}, {}, 0, 0
    ordered_cents = sum(int(line["quantity"]) * int(line["unit_cost_cents"]) for line in lines)
    line_cost = {
        (int(line["po_id"]), int(line["line_id"])): int(line["unit_cost_cents"]) for line in lines
    }
    received_units = {
        (int(line["po_id"]), int(line["line_id"])): int(line["received_quantity"]) for line in lines
    }

    spend: dict[int, int] = {}
    orders: dict[int, set[int]] = {}
    matched: dict[tuple[int, int], int] = {}
    audit_rows = store.fetch_all(
        "SELECT audit.detail AS detail, assets.depot_id AS depot_id "
        "FROM audit_log audit JOIN assets ON assets.id = audit.entity_id "
        "WHERE audit.action = 'asset.create' AND audit.entity = 'asset'"
    )
    for row in audit_rows:
        found = _RECEIVED_ASSET.match(str(row["detail"]))
        if found is None:
            continue
        key = (int(found.group(1)), int(found.group(2)))
        if key not in line_cost or matched.get(key, 0) >= received_units[key]:
            continue
        matched[key] = matched.get(key, 0) + 1
        depot_id = int(row["depot_id"])
        spend[depot_id] = spend.get(depot_id, 0) + line_cost[key]
        orders.setdefault(depot_id, set()).add(key[0])
    attributed = sum(spend.values())
    return (
        spend,
        {depot_id: len(po_ids) for depot_id, po_ids in orders.items()},
        ordered_cents - attributed,
        ordered_cents,
    )
