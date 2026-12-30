"""Depot efficiency loading: replacement capital and counter work.

The two set-based reads behind :mod:`kitward.depot_efficiency`:
replacement capital with its rentable split per depot from the
current register, and throughput counts — distinct rentals checked
out and returned, done maintenance orders, received transfers,
completed deliveries — attributed to every depot a rental touched,
so depot counts can sum above the fleet's.
"""

from __future__ import annotations

from kitward.store import Store

WORK_KEYS = (
    "checkouts",
    "returns",
    "maintenance_orders_done",
    "transfers_in",
    "transfers_out",
    "deliveries_done",
)


def capital(store: Store) -> dict[str, dict[str, int]]:
    """Replacement capital and rentable split per depot, current register."""
    rows = store.fetch_all(
        """
        SELECT d.code AS depot_code,
               COALESCE(SUM(a.replacement_cents), 0) AS replacement_cents,
               SUM(a.status IN ('available', 'maintenance')) AS rentable_assets,
               SUM(a.status IN ('retired', 'lost')) AS unrentable_assets
        FROM depots d LEFT JOIN assets a ON a.depot_id = d.id
        GROUP BY d.code
        """
    )
    return {
        row["depot_code"]: {
            "replacement_cents": int(row["replacement_cents"]),
            "rentable_asset_count": int(row["rentable_assets"] or 0),
            "unrentable_asset_count": int(row["unrentable_assets"] or 0),
        }
        for row in rows
    }


def throughput(store: Store, start_text: str, end_text: str) -> dict[str, dict[str, int]]:
    """Counter work per depot; cross-depot rentals count in each depot."""
    counts: dict[str, dict[str, int]] = {}

    def bucket(code: str) -> dict[str, int]:
        return counts.setdefault(code, dict.fromkeys(WORK_KEYS, 0))

    rentals = store.fetch_all(
        """
        SELECT d.code AS depot_code,
               COUNT(DISTINCT CASE WHEN rt.checked_out_at >= ? AND rt.checked_out_at < ?
                                   THEN rt.id END) AS checkouts,
               COUNT(DISTINCT CASE WHEN rt.returned_at >= ? AND rt.returned_at < ?
                                   THEN rt.id END) AS returns
        FROM depots d
        LEFT JOIN assets a ON a.depot_id = d.id
        LEFT JOIN reservation_lines rl ON rl.asset_id = a.id
        LEFT JOIN rentals rt ON rt.reservation_id = rl.reservation_id
        GROUP BY d.code
        """,
        (start_text, end_text, start_text, end_text),
    )
    for row in rentals:
        entry = bucket(row["depot_code"])
        entry["checkouts"] = int(row["checkouts"])
        entry["returns"] = int(row["returns"])

    events = store.fetch_all(
        """
        SELECT d.code AS depot_code, 'maintenance_orders_done' AS kind, COUNT(*) AS n
        FROM maintenance_orders mo
        JOIN assets a ON a.id = mo.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE mo.status = 'done' AND mo.starts_at >= ? AND mo.starts_at < ?
        GROUP BY d.code
        UNION ALL
        SELECT f.code, 'transfers_out', COUNT(*) FROM transfers tr
        JOIN depots f ON f.id = tr.from_depot_id
        WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ?
        GROUP BY f.code
        UNION ALL
        SELECT t.code, 'transfers_in', COUNT(*) FROM transfers tr
        JOIN depots t ON t.id = tr.to_depot_id
        WHERE tr.status = 'received' AND tr.starts_at >= ? AND tr.starts_at < ?
        GROUP BY t.code
        UNION ALL
        SELECT d.code, 'deliveries_done', COUNT(DISTINCT dv.id) FROM deliveries dv
        JOIN rentals rt ON rt.id = dv.rental_id
        JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE dv.status = 'done' AND dv.completed_at >= ? AND dv.completed_at < ?
        GROUP BY d.code
        """,
        (start_text, end_text) * 4,
    )
    for row in events:
        bucket(row["depot_code"])[row["kind"]] += int(row["n"])
    return counts
