"""Per-asset reports: event history and lifetime return.

Split out of :mod:`kitward.reports` at the per-asset seam. Like the
reports there, these are read-only queries, money stays in integer
cents, and charge splitting across a rental's reservation lines is
exact to the cent.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import require_code


def asset_history(store: Store, asset_code: str) -> list[dict[str, Any]]:
    """Chronological event trail for one asset.

    Merges the asset's reservations and rental check-outs/returns,
    maintenance orders, inspections, depot transfers and audit-log rows
    recorded against the asset, oldest first. Each event carries the
    instant it happened (``at``), a ``kind`` and a human ``detail`` line
    with the ids and amounts an operator needs to follow it up.
    """
    code = require_code(asset_code, field="asset_code")
    asset = store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,))
    if asset is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    asset_id = int(asset["id"])
    return store.fetch_all(
        """
        SELECT at, kind, detail FROM (
            SELECT r.starts_at AS at,
                   'reservation' AS kind,
                   'reservation #' || r.id || ' ' || r.status
                       || ' for ' || cu.code
                       || ' from ' || r.starts_at || ' to ' || r.ends_at AS detail
            FROM reservation_lines rl
            JOIN reservations r ON r.id = rl.reservation_id
            JOIN customers cu ON cu.id = r.customer_id
            WHERE rl.asset_id = ?
            UNION ALL
            SELECT rt.checked_out_at,
                   'rental_checkout',
                   'rental #' || rt.id || ' checked out, due ' || rt.due_at
                       || ', deposit held ' || rt.deposit_held_cents || ' cents'
            FROM reservation_lines rl
            JOIN rentals rt ON rt.reservation_id = rl.reservation_id
            WHERE rl.asset_id = ?
            UNION ALL
            SELECT rt.returned_at,
                   'rental_return',
                   'rental #' || rt.id || ' returned'
            FROM reservation_lines rl
            JOIN rentals rt ON rt.reservation_id = rl.reservation_id
            WHERE rl.asset_id = ? AND rt.returned_at IS NOT NULL
            UNION ALL
            SELECT mo.starts_at,
                   'maintenance',
                   'maintenance #' || mo.id || ' ' || mo.kind || ' ' || mo.status
                       || ' from ' || mo.starts_at || ' to ' || mo.ends_at
                       || ', cost ' || mo.cost_cents || ' cents'
                       || CASE WHEN mo.note <> '' THEN ': ' || mo.note ELSE '' END
            FROM maintenance_orders mo
            WHERE mo.asset_id = ?
            UNION ALL
            SELECT i.created_at,
                   'inspection',
                   'inspection #' || i.id || ' ' || i.result
                       || ', damage ' || i.damage_cents || ' cents'
                       || CASE WHEN i.rental_id IS NOT NULL
                               THEN ' on rental #' || i.rental_id ELSE '' END
                       || CASE WHEN i.note <> '' THEN ': ' || i.note ELSE '' END
            FROM inspections i
            WHERE i.asset_id = ?
            UNION ALL
            SELECT t.starts_at,
                   'transfer',
                   'transfer #' || t.id || ' ' || t.status
                       || ' from ' || fd.code || ' to ' || td.code
                       || CASE WHEN t.note <> '' THEN ': ' || t.note ELSE '' END
            FROM transfers t
            JOIN depots fd ON fd.id = t.from_depot_id
            JOIN depots td ON td.id = t.to_depot_id
            WHERE t.asset_id = ?
            UNION ALL
            SELECT al.created_at,
                   'audit',
                   al.action || ' by ' || al.actor
                       || CASE WHEN al.detail <> '' THEN ': ' || al.detail ELSE '' END
            FROM audit_log al
            WHERE al.entity IN ('asset', 'assets') AND al.entity_id = ?
        )
        ORDER BY at, kind, detail
        """,
        (asset_id,) * 7,
    )


def asset_roi(store: Store, asset_code: str) -> dict[str, Any]:
    """Lifetime return on one asset against its replacement cost.

    Revenue is rental, late and damage charges on rentals containing the
    asset, split evenly across each rental's reservation lines with
    remainder cents to the first line by asset code, matching the depot
    split in :func:`revenue`; cleaning, delivery and other charges are
    operating pass-throughs and are excluded. Maintenance cost counts
    ``done`` orders only. ``rented_days`` sums checkout to return, or to
    the due instant for rentals still out. ``payback_percent`` is net
    contribution (revenue less maintenance) as a percentage of
    replacement cost, or ``None`` when replacement cost is zero.
    """
    code = require_code(asset_code, field="asset_code")
    asset = store.fetch_one(
        "SELECT a.id, a.name, a.replacement_cents, d.code AS depot_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",
        (code,),
    )
    if asset is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    asset_id = int(asset["id"])
    revenue_rows = store.fetch_all(
        """
        WITH line_positions AS (
            SELECT rl.reservation_id AS reservation_id,
                   rl.asset_id AS asset_id,
                   COUNT(*) OVER (PARTITION BY rl.reservation_id) AS line_count,
                   ROW_NUMBER() OVER (
                       PARTITION BY rl.reservation_id ORDER BY a.code
                   ) AS position
            FROM reservation_lines rl
            JOIN assets a ON a.id = rl.asset_id
        )
        SELECT c.kind AS kind,
               SUM(c.amount_cents / lp.line_count
                   + CASE WHEN lp.position = 1
                          THEN c.amount_cents
                               - (c.amount_cents / lp.line_count) * lp.line_count
                          ELSE 0 END) AS total_cents
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        JOIN line_positions lp ON lp.reservation_id = rt.reservation_id
        WHERE lp.asset_id = ? AND c.kind IN ('rental', 'late', 'damage')
        GROUP BY c.kind
        """,
        (asset_id,),
    )
    by_kind = {row["kind"]: int(row["total_cents"]) for row in revenue_rows}
    rental_row = store.fetch_one(
        """
        SELECT COUNT(DISTINCT rt.id) AS rental_count,
               COALESCE(SUM(CAST(strftime('%s', COALESCE(rt.returned_at, rt.due_at))
                                 - strftime('%s', rt.checked_out_at) AS INTEGER)), 0)
                   AS rented_seconds
        FROM reservation_lines rl
        JOIN rentals rt ON rt.reservation_id = rl.reservation_id
        WHERE rl.asset_id = ?
        """,
        (asset_id,),
    )
    maintenance_row = store.fetch_one(
        "SELECT COALESCE(SUM(cost_cents), 0) AS cost_cents, COUNT(*) AS order_count "
        "FROM maintenance_orders WHERE asset_id = ? AND status = 'done'",
        (asset_id,),
    )
    revenue_cents = sum(by_kind.values())
    maintenance_cents = int(maintenance_row["cost_cents"]) if maintenance_row else 0
    net_cents = revenue_cents - maintenance_cents
    replacement_cents = int(asset["replacement_cents"])
    rented_seconds = int(rental_row["rented_seconds"]) if rental_row else 0
    payback = (
        float(
            (Decimal(net_cents * 100) / Decimal(replacement_cents)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
        if replacement_cents > 0
        else None
    )
    return {
        "asset_code": code,
        "name": asset["name"],
        "depot_code": asset["depot_code"],
        "rental_revenue_cents": by_kind.get("rental", 0),
        "late_revenue_cents": by_kind.get("late", 0),
        "damage_revenue_cents": by_kind.get("damage", 0),
        "revenue_cents": revenue_cents,
        "maintenance_cost_cents": maintenance_cents,
        "maintenance_orders": int(maintenance_row["order_count"]) if maintenance_row else 0,
        "net_cents": net_cents,
        "rental_count": int(rental_row["rental_count"]) if rental_row else 0,
        "rented_seconds": rented_seconds,
        "rented_days": float(
            (Decimal(rented_seconds) / Decimal(86400)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        ),
        "replacement_cents": replacement_cents,
        "payback_percent": payback,
    }
