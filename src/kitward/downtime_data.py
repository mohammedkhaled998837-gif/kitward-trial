"""Data loading for downtime analysis.

Split from kitward.asset_downtime at the loading seam: assets in
scope and their actual/planned downtime events.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.validation import require_code


def _assets(
    store: Store,
    asset_code: str | None,
    depot_code: str | None,
    category_code: str | None,
) -> list[dict[str, Any]]:
    asset = require_code(asset_code, field="asset_code") if asset_code is not None else None
    depot = require_code(depot_code, field="depot_code") if depot_code is not None else None
    category = (
        require_code(category_code, field="category_code") if category_code is not None else None
    )
    checks = (
        (asset, "SELECT id FROM assets WHERE code = ?", "asset"),
        (depot, "SELECT id FROM depots WHERE code = ?", "depot"),
        (category, "SELECT id FROM categories WHERE code = ?", "category"),
    )
    for code, query, label in checks:
        if code is not None and store.fetch_one(query, (code,)) is None:
            raise NotFoundError(f"no {label} with code {code!r}", code=f"{label}_not_found")
    return _scoped_assets(
        store,
        "a.id AS id, a.code AS code, a.status AS status, "
        "a.created_at AS created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot,
        category,
        asset,
    )


def _events(
    store: Store, start_text: str, end_text: str
) -> tuple[dict[int, list[dict[str, Any]]], dict[int, dict[str, int]]]:
    """Actual events and planned counts per asset; cancelled excluded."""
    events: dict[int, list[dict[str, Any]]] = {}
    planned: dict[int, dict[str, int]] = {}
    rows = store.fetch_all(
        "SELECT id, asset_id, 'maintenance' AS cause, kind, starts_at, ends_at, status "
        "FROM maintenance_orders WHERE status != 'cancelled' "
        "AND starts_at < ? AND ends_at > ? "
        "UNION ALL "
        "SELECT id, asset_id, 'transfer', NULL, starts_at, ends_at, status "
        "FROM transfers WHERE status != 'cancelled' "
        "AND starts_at < ? AND ends_at > ? "
        "ORDER BY asset_id, starts_at, cause, id",
        (end_text, start_text, end_text, start_text),
    )
    for row in rows:
        asset_id = int(row["asset_id"])
        if row["status"] in ("scheduled", "planned"):
            key = (
                "scheduled_maintenance_orders"
                if row["cause"] == "maintenance"
                else "planned_transfers"
            )
            counts = planned.setdefault(
                asset_id, {"scheduled_maintenance_orders": 0, "planned_transfers": 0}
            )
            counts[key] += 1
            continue
        events.setdefault(asset_id, []).append(
            {
                "cause": str(row["cause"]),
                "kind": str(row["kind"]) if row["kind"] is not None else None,
                "source_id": int(row["id"]),
                "status": str(row["status"]),
                "starts_at": parse_instant(str(row["starts_at"])),
                "ends_at": parse_instant(str(row["ends_at"])),
            }
        )
    return events, planned
