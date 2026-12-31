"""The one maintenance reader every trend metric shares.

Maintenance orders overlapping the half-open window, with the
asset's current register home (depot, category, status) beside
each order, so a scope can attribute cost and downtime without
reading the register itself. Overlap decides membership: an
order ending at the window start is out.
"""

from __future__ import annotations

from dataclasses import dataclass

from kitward.store import Store


@dataclass(frozen=True)
class MaintenanceRow:
    """One maintenance order overlapping the window."""

    order_id: int
    asset_id: int
    category_id: int
    depot_id: int
    depot_code: str
    category_code: str
    asset_status: str
    kind: str
    starts_at: str
    ends_at: str
    status: str
    cost_cents: int
    month: str


def read_maintenance(store: Store, start_text: str, end_text: str) -> list[MaintenanceRow]:
    """Every maintenance order overlapping ``[start, end)``, id order.

    ``month`` is the order's start month; metrics that spread an
    order across months clip ``starts_at``/``ends_at`` themselves.
    """
    return [
        MaintenanceRow(
            order_id=int(row["id"]),
            asset_id=int(row["asset_id"]),
            category_id=int(row["category_id"]),
            depot_id=int(row["depot_id"]),
            depot_code=str(row["depot_code"]),
            category_code=str(row["category_code"]),
            asset_status=str(row["asset_status"]),
            kind=str(row["kind"]),
            starts_at=str(row["starts_at"]),
            ends_at=str(row["ends_at"]),
            status=str(row["status"]),
            cost_cents=int(row["cost_cents"]),
            month=str(row["month"]),
        )
        for row in store.fetch_all(
            """
            SELECT mo.id, mo.asset_id, a.category_id, a.depot_id,
                   a.status AS asset_status, d.code AS depot_code,
                   c.code AS category_code, mo.kind, mo.starts_at,
                   mo.ends_at, mo.status, mo.cost_cents,
                   substr(mo.starts_at, 1, 7) AS month
            FROM maintenance_orders mo
            JOIN assets a ON a.id = mo.asset_id
            JOIN depots d ON d.id = a.depot_id
            JOIN categories c ON c.id = a.category_id
            WHERE mo.starts_at < ? AND mo.ends_at > ?
            ORDER BY mo.id
            """,
            (end_text, start_text),
        )
    ]
