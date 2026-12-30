"""Asset reliability cohort loading.

The loading layer behind ``asset_reliability``: the in-scope asset
register (filter codes checked, unknown codes refused typed), the
maintenance orders overlapping the window, the inspection tallies
inside it, and the hire intervals touching it -- each grouped by
asset id for the report assembly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code


def assets(
    store: Store, asset_code: str | None, depot_code: str | None, category_code: str | None
) -> list[dict[str, Any]]:
    codes = {
        label: require_code(value, field=f"{label}_code") if value is not None else None
        for label, value in (
            ("asset", asset_code),
            ("depot", depot_code),
            ("category", category_code),
        )
    }
    asset, depot, category = codes["asset"], codes["depot"], codes["category"]
    tables = {"asset": "assets", "depot": "depots", "category": "categories"}
    for label, code in codes.items():
        query = f"SELECT id FROM {tables[label]} WHERE code = ?"  # noqa: S608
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


def orders(store: Store, start: datetime, end: datetime) -> dict[int, list[dict[str, Any]]]:
    rows = store.fetch_all(
        "SELECT id, asset_id, kind, starts_at, ends_at, status, cost_cents "
        "FROM maintenance_orders WHERE starts_at < ? AND ends_at > ? "
        "ORDER BY asset_id, starts_at, id",
        (format_instant(end), format_instant(start)),
    )
    by_asset: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_asset.setdefault(int(row["asset_id"]), []).append(
            {
                "id": int(row["id"]),
                "kind": str(row["kind"]),
                "status": str(row["status"]),
                "cost_cents": int(row["cost_cents"]),
                "starts_at": parse_instant(str(row["starts_at"])),
                "ends_at": parse_instant(str(row["ends_at"])),
            }
        )
    return by_asset


def inspections(store: Store, start: datetime, end: datetime) -> dict[int, dict[str, int]]:
    rows = store.fetch_all(
        "SELECT asset_id, result, COUNT(*) AS n, SUM(damage_cents) AS damage "
        "FROM inspections WHERE created_at >= ? AND created_at < ? "
        "GROUP BY asset_id, result",
        (format_instant(start), format_instant(end)),
    )
    by_asset: dict[int, dict[str, int]] = {}
    for row in rows:
        entry = by_asset.setdefault(int(row["asset_id"]), {"pass": 0, "fail": 0, "damage_cents": 0})
        entry[str(row["result"])] = int(row["n"])
        entry["damage_cents"] += int(row["damage"] or 0)
    return by_asset


def hire(store: Store, start: datetime, end: datetime) -> dict[int, dict[str, Any]]:
    rows = store.fetch_all(
        "SELECT l.asset_id AS asset_id, r.checked_out_at AS checked_out_at, "
        "r.returned_at AS returned_at FROM rentals r "
        "JOIN reservation_lines l ON l.reservation_id = r.reservation_id "
        "WHERE r.checked_out_at < ? AND (r.returned_at IS NULL OR r.returned_at > ?)",
        (format_instant(end), format_instant(start)),
    )
    by_asset: dict[int, dict[str, Any]] = {}
    for row in rows:
        entry = by_asset.setdefault(
            int(row["asset_id"]), {"intervals": [], "started": 0, "completed": 0}
        )
        checked_out = parse_instant(str(row["checked_out_at"]))
        returned = (
            parse_instant(str(row["returned_at"])) if row["returned_at"] is not None else None
        )
        entry["intervals"].append((checked_out, returned if returned is not None else end))
        if start <= checked_out < end:
            entry["started"] += 1
        if returned is not None and start <= returned < end:
            entry["completed"] += 1
    return by_asset
