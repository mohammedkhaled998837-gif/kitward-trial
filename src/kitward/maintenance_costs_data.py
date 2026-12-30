"""Data loading for maintenance cost analysis.

Split from kitward.maintenance_costs at the loading seam: the
filtered asset list, done and open orders, meter hours and the
rental revenue split across reservation lines.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.validation import require_code


def _assets(
    store: Store, asset_code: str | None, category_code: str | None
) -> list[dict[str, Any]]:
    """Assets matching the filters, refusing codes that do not exist."""
    asset = require_code(asset_code, field="asset_code") if asset_code is not None else None
    category = (
        require_code(category_code, field="category_code") if category_code is not None else None
    )
    if (
        asset is not None
        and store.fetch_one("SELECT id FROM assets WHERE code = ?", (asset,)) is None
    ):
        raise NotFoundError(f"no asset with code {asset!r}", code="asset_not_found")
    if (
        category is not None
        and store.fetch_one("SELECT id FROM categories WHERE code = ?", (category,)) is None
    ):
        raise NotFoundError(f"no category with code {category!r}", code="category_not_found")
    return _scoped_assets(
        store,
        "a.id AS id, a.code AS code, a.name AS name, "
        "a.status AS status, c.code AS category_code, "
        "d.code AS depot_code",
        None,
        category,
        asset,
    )


def _done_orders(store: Store, lookback_start: str, end_text: str) -> list[dict[str, Any]]:
    """Done orders from the repeat lookback to the window end.

    Orders before the window are fetched only so a repeat can see its
    predecessor; they contribute no cost or downtime themselves.
    """
    return store.fetch_all(
        "SELECT asset_id, kind, starts_at, ends_at, cost_cents "
        "FROM maintenance_orders "
        "WHERE status = 'done' AND starts_at >= ? AND starts_at < ? "
        "ORDER BY asset_id, starts_at, id",
        (lookback_start, end_text),
    )


def _open_orders(store: Store, start_text: str, end_text: str) -> dict[int, dict[str, int]]:
    rows = store.fetch_all(
        "SELECT asset_id, COUNT(*) AS n, SUM(cost_cents) AS committed_cents "
        "FROM maintenance_orders "
        "WHERE status IN ('scheduled', 'in_progress') "
        "AND starts_at >= ? AND starts_at < ? "
        "GROUP BY asset_id",
        (start_text, end_text),
    )
    return {
        int(row["asset_id"]): {
            "open_orders": int(row["n"]),
            "committed_cents": int(row["committed_cents"]),
        }
        for row in rows
    }


def _meter_hours(store: Store, start_text: str, end_text: str) -> dict[int, dict[str, int]]:
    rows = store.fetch_all(
        "SELECT asset_id, COUNT(*) AS n, SUM(delta_hours) AS hours "
        "FROM meter_readings "
        "WHERE recorded_at >= ? AND recorded_at < ? "
        "GROUP BY asset_id",
        (start_text, end_text),
    )
    return {
        int(row["asset_id"]): {"readings": int(row["n"]), "hours": int(row["hours"])}
        for row in rows
    }


def _rental_revenue(store: Store, start_text: str, end_text: str) -> dict[int, dict[str, int]]:
    """Window rental charges split across lines, remainder to first code."""
    rows = store.fetch_all(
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
        SELECT lp.asset_id AS asset_id,
               COUNT(DISTINCT rt.id) AS rental_count,
               SUM(c.amount_cents / lp.line_count
                   + CASE WHEN lp.position = 1
                          THEN c.amount_cents
                               - (c.amount_cents / lp.line_count) * lp.line_count
                          ELSE 0 END) AS revenue_cents
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        JOIN line_positions lp ON lp.reservation_id = rt.reservation_id
        WHERE c.kind = 'rental' AND c.created_at >= ? AND c.created_at < ?
        GROUP BY lp.asset_id
        """,
        (start_text, end_text),
    )
    return {
        int(row["asset_id"]): {
            "rental_count": int(row["rental_count"]),
            "revenue_cents": int(row["revenue_cents"]),
        }
        for row in rows
    }
