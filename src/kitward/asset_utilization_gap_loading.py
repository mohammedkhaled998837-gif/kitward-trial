"""Loading for the asset utilisation gap report.

Register selection, exposure framing, interval clipping and the
window revenue split live here so the report module stays
validation and assembly only. Booked is merged confirmed/fulfilled
lines; maintenance is ``done``/``in_progress`` orders and transfer
is ``received``/``in_transit`` transfers, matching the downtime
report; scheduled/planned records are counted beside the figures.
Actual revenue splits window charges evenly across lines,
remainder to the first by depot then asset, reconciling with
out-of-scope and line-less charges. Read-only.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.asset_utilization_gap_support import RENTABLE, Interval
from kitward.store import Store
from kitward.timeparse import parse_instant


@dataclass
class GapData:
    """Everything the gap report assembly reads, loaded in one pass."""

    in_scope: list[dict[str, Any]]
    exposure_start: dict[int, datetime]
    booked_by_asset: dict[int, list[Interval]]
    hires_by_asset: dict[int, int]
    maintenance_by_asset: dict[int, list[Interval]]
    transfer_by_asset: dict[int, list[Interval]]
    scheduled_by_asset: dict[int, int]
    planned_by_asset: dict[int, int]
    excluded_unrentable: int
    excluded_not_in_service: int
    revenue_by_asset: dict[int, int]
    revenue_totals: dict[str, int]


def load(
    store: Store,
    *,
    start: datetime,
    end: datetime,
    start_text: str,
    end_text: str,
    depot: str | None,
    category: str | None,
    include_code: str | None,
) -> GapData:
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.daily_rate_cents, "
        "a.created_at, c.code AS category_code, d.code AS depot_code",
        depot,
        category,
    )
    exposure_start: dict[int, datetime] = {}
    excluded_unrentable = excluded_not_in_service = 0
    in_scope: list[dict[str, Any]] = []
    for asset in assets:
        registered = parse_instant(str(asset["created_at"]), field="created_at")
        if registered >= end:
            excluded_not_in_service += 1
            continue
        if asset["status"] not in RENTABLE and asset["code"] != include_code:
            excluded_unrentable += 1
            continue
        exposure_start[int(asset["id"])] = max(start, registered)
        in_scope.append(asset)

    def clipped(rows: list[dict[str, Any]]) -> dict[int, list[Interval]]:
        by_asset: dict[int, list[Interval]] = {}
        for row in rows:
            asset_id = int(row["asset_id"])
            if asset_id not in exposure_start:
                continue
            low = max(
                exposure_start[asset_id], parse_instant(str(row["starts_at"]), field="starts_at")
            )
            high = min(end, parse_instant(str(row["ends_at"]), field="ends_at"))
            if high > low:
                by_asset.setdefault(asset_id, []).append((low, high))
        return by_asset

    line_rows = store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?",
        (end_text, start_text),
    )
    booked_by_asset = clipped(line_rows)
    hires_by_asset = {asset_id: len(iv) for asset_id, iv in booked_by_asset.items()}

    def event_rows(table: str) -> list[dict[str, Any]]:
        # ``table`` is a fixed name chosen here, never caller input.
        return store.fetch_all(
            f"SELECT asset_id, starts_at, ends_at, status FROM {table} "  # noqa: S608
            "WHERE status != 'cancelled' AND starts_at < ? AND ends_at > ?",
            (end_text, start_text),
        )

    maintenance_rows, transfer_rows = event_rows("maintenance_orders"), event_rows("transfers")
    maintenance_by_asset = clipped(
        [row for row in maintenance_rows if row["status"] in ("done", "in_progress")]
    )
    transfer_by_asset = clipped(
        [row for row in transfer_rows if row["status"] in ("received", "in_transit")]
    )

    def counted(rows: list[dict[str, Any]], status: str) -> dict[int, int]:
        return dict(
            Counter(
                int(r["asset_id"])
                for r in rows
                if r["status"] == status and int(r["asset_id"]) in exposure_start
            )
        )

    scheduled_by_asset = counted(maintenance_rows, "scheduled")
    planned_by_asset = counted(transfer_rows, "planned")

    reported_ids = {int(asset["id"]) for asset in in_scope}
    revenue_by_asset, revenue_totals = revenue(store, start_text, end_text, reported_ids)
    return GapData(
        in_scope=in_scope,
        exposure_start=exposure_start,
        booked_by_asset=booked_by_asset,
        hires_by_asset=hires_by_asset,
        maintenance_by_asset=maintenance_by_asset,
        transfer_by_asset=transfer_by_asset,
        scheduled_by_asset=scheduled_by_asset,
        planned_by_asset=planned_by_asset,
        excluded_unrentable=excluded_unrentable,
        excluded_not_in_service=excluded_not_in_service,
        revenue_by_asset=revenue_by_asset,
        revenue_totals=revenue_totals,
    )


def revenue(
    store: Store, start_text: str, end_text: str, reported_ids: set[int]
) -> tuple[dict[int, int], dict[str, int]]:
    """Window charges split across lines; reported shares reconcile."""
    charge_lines = store.fetch_all(
        "SELECT ch.id AS charge_id, ch.amount_cents, rl.asset_id, "
        "d.code AS depot_code, a.code AS asset_code FROM charges ch "
        "JOIN rentals rn ON rn.id = ch.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rn.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? "
        "ORDER BY ch.id, d.code, a.code",
        (start_text, end_text),
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in charge_lines:
        grouped.setdefault(int(row["charge_id"]), []).append(row)
    by_asset: dict[int, int] = {}
    reported = out_of_scope = 0
    for rows in grouped.values():
        amount = int(rows[0]["amount_cents"])
        if amount >= 0:
            share, remainder = divmod(amount, len(rows))
        else:
            share, remainder = -((-amount) // len(rows)), -((-amount) % len(rows))
        for index, row in enumerate(rows):
            cents = share + (remainder if index == 0 else 0)
            if int(row["asset_id"]) in reported_ids:
                by_asset[int(row["asset_id"])] = by_asset.get(int(row["asset_id"]), 0) + cents
                reported += cents
            else:
                out_of_scope += cents
    unattributed_row = store.fetch_one(
        "SELECT COALESCE(SUM(ch.amount_cents), 0) AS total FROM charges ch "
        "JOIN rentals rn ON rn.id = ch.rental_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND NOT EXISTS "
        "(SELECT 1 FROM reservation_lines rl WHERE rl.reservation_id = rn.reservation_id)",
        (start_text, end_text),
    )
    unattributed = int(unattributed_row["total"]) if unattributed_row else 0
    return by_asset, {
        "total_charges_cents": reported + out_of_scope + unattributed,
        "reported_revenue_cents": reported,
        "out_of_scope_revenue_cents": out_of_scope,
        "unattributed_revenue_cents": unattributed,
    }
