"""Hold loading and interval merging for availability calendars.

The holds are exactly the ones that block a new window elsewhere in
Kitward (see :mod:`kitward.blocks`): ``confirmed`` and ``fulfilled``
reservations, ``scheduled`` and ``in_progress`` maintenance orders, and
``planned`` and ``in_transit`` transfers. One union query fetches them
for an asset, a depot or the whole fleet, clipped to the report window;
Python only merges intervals and shapes rows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.blocks import BLOCKING_BOOKINGS, BLOCKING_MAINTENANCE, BLOCKING_TRANSFERS
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


def busy_rows(
    store: Store,
    start_text: str,
    end_text: str,
    *,
    asset_id: int | None = None,
    depot_id: int | None = None,
) -> list[dict[str, Any]]:
    """Every live hold overlapping the window, clipped to it, in one query.

    Stored instants are canonical UTC text, so the scalar ``MAX``/``MIN``
    clipping and the strict-inequality overlap test are chronological.
    ``asset_id`` and ``depot_id`` narrow the same query; both unset means
    the whole fleet.
    """
    rows = store.fetch_all(
        """
        SELECT a.id AS asset_id, a.code AS asset_code, d.code AS depot_code,
               hold.kind AS kind, hold.source_id AS source_id,
               hold.status AS status,
               hold.starts_at AS starts_at, hold.ends_at AS ends_at
        FROM (
            SELECT rl.asset_id AS asset_id, 'reservation' AS kind,
                   r.id AS source_id, r.status AS status,
                   MAX(r.starts_at, ?) AS starts_at,
                   MIN(r.ends_at, ?) AS ends_at
            FROM reservations r
            JOIN reservation_lines rl ON rl.reservation_id = r.id
            WHERE r.status IN (?, ?) AND r.starts_at < ? AND r.ends_at > ?
            UNION ALL
            SELECT mo.asset_id, 'maintenance', mo.id, mo.status,
                   MAX(mo.starts_at, ?), MIN(mo.ends_at, ?)
            FROM maintenance_orders mo
            WHERE mo.status IN (?, ?) AND mo.starts_at < ? AND mo.ends_at > ?
            UNION ALL
            SELECT t.asset_id, 'transfer', t.id, t.status,
                   MAX(t.starts_at, ?), MIN(t.ends_at, ?)
            FROM transfers t
            WHERE t.status IN (?, ?) AND t.starts_at < ? AND t.ends_at > ?
        ) AS hold
        JOIN assets a ON a.id = hold.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE (? IS NULL OR a.id = ?) AND (? IS NULL OR a.depot_id = ?)
        ORDER BY a.code, hold.starts_at, hold.ends_at, hold.kind, hold.source_id
        """,
        (
            start_text,
            end_text,
            *BLOCKING_BOOKINGS,
            end_text,
            start_text,
            start_text,
            end_text,
            *BLOCKING_MAINTENANCE,
            end_text,
            start_text,
            start_text,
            end_text,
            *BLOCKING_TRANSFERS,
            end_text,
            start_text,
            asset_id,
            asset_id,
            depot_id,
            depot_id,
        ),
    )
    return [dict(row) for row in rows]


def merge(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge one asset's clipped holds into busy blocks.

    Overlapping and merely touching holds merge: either way there is no
    free instant between them. Every contributing hold stays listed under
    ``sources`` with its own clipped window, in start order.
    """
    blocks: list[dict[str, Any]] = []
    for row in rows:
        start = parse_instant(str(row["starts_at"]))
        end = parse_instant(str(row["ends_at"]))
        source = {
            "kind": row["kind"],
            "id": int(row["source_id"]),
            "status": row["status"],
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
        }
        if blocks and start <= blocks[-1]["_end"]:
            if end > blocks[-1]["_end"]:
                blocks[-1]["_end"] = end
            blocks[-1]["sources"].append(source)
        else:
            blocks.append({"_start": start, "_end": end, "sources": [source]})
    merged: list[dict[str, Any]] = []
    for block in blocks:
        merged.append(
            {
                "starts_at": format_instant(block["_start"]),
                "ends_at": format_instant(block["_end"]),
                "seconds": int((block["_end"] - block["_start"]).total_seconds()),
                "sources": block["sources"],
            }
        )
    return merged


def free_gaps(blocks: list[dict[str, Any]], start: datetime, end: datetime) -> list[dict[str, Any]]:
    """The complement of the busy blocks inside the window."""
    gaps: list[dict[str, Any]] = []
    cursor = start
    for block in blocks:
        block_start = parse_instant(str(block["starts_at"]))
        block_end = parse_instant(str(block["ends_at"]))
        if block_start > cursor:
            gaps.append(_gap(cursor, block_start))
        cursor = max(cursor, block_end)
    if cursor < end:
        gaps.append(_gap(cursor, end))
    return gaps


def _gap(start: datetime, end: datetime) -> dict[str, Any]:
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "seconds": int((end - start).total_seconds()),
    }


def fleet_assets(store: Store, *, depot_id: int | None = None) -> list[dict[str, Any]]:
    """Assets with their depot, optionally one depot's, ordered by code."""
    rows = store.fetch_all(
        """
        SELECT a.id AS asset_id, a.code AS asset_code, a.status AS status,
               d.code AS depot_code
        FROM assets a
        JOIN depots d ON d.id = a.depot_id
        WHERE (? IS NULL OR a.depot_id = ?)
        ORDER BY d.code, a.code
        """,
        (depot_id, depot_id),
    )
    return [dict(row) for row in rows]


def merged_by_asset(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["asset_id"]), []).append(row)
    return {asset_id: merge(asset_rows) for asset_id, asset_rows in grouped.items()}
