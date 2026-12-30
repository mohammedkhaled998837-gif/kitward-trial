"""Cohort loading for asset turnover: the scoped register and figures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store
from kitward.timeparse import parse_instant

__all__ = ["CohortData", "load"]


@dataclass(frozen=True)
class CohortData:
    """Everything the turnover report reads, loaded in one pass."""

    assets: list[dict[str, Any]]
    intervals_by_asset: dict[int, list[tuple[datetime, datetime]]]
    hires: dict[int, dict[str, Any]]
    money: dict[int, dict[str, int]]
    total_charges: int
    out_of_scope: int
    unattributed: int
    maintenance: dict[int, int]


def load(
    store: Store,
    start: datetime,
    end: datetime,
    start_text: str,
    end_text: str,
    depot: str | None,
    category: str | None,
) -> CohortData:
    """Load the scoped assets and their window figures."""
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.daily_rate_cents, "
        "a.replacement_cents, a.created_at, c.code AS category_code, "
        "d.code AS depot_code",
        depot,
        category,
    )
    scoped_ids = {int(asset["id"]) for asset in assets}

    lines = store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?",
        (end_text, start_text),
    )
    intervals_by_asset: dict[int, list[tuple[datetime, datetime]]] = {}
    for line in lines:
        if int(line["asset_id"]) not in scoped_ids:
            continue
        line_start = max(start, parse_instant(str(line["starts_at"]), field="starts_at"))
        line_end = min(end, parse_instant(str(line["ends_at"]), field="ends_at"))
        if line_end > line_start:
            intervals_by_asset.setdefault(int(line["asset_id"]), []).append((line_start, line_end))

    hires: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT rl.asset_id, r.customer_id, rn.checked_out_at, rn.returned_at "
        "FROM rentals rn JOIN reservations r ON r.id = rn.reservation_id "
        "JOIN reservation_lines rl ON rl.reservation_id = r.id "
        "WHERE rn.checked_out_at >= ? AND rn.checked_out_at < ?",
        (start_text, end_text),
    ):
        asset_id = int(row["asset_id"])
        if asset_id not in scoped_ids:
            continue
        entry = hires.setdefault(
            asset_id, {"started": 0, "completed": 0, "seconds": 0, "customers": set()}
        )
        checked_out = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        returned = (
            None
            if row["returned_at"] is None
            else parse_instant(str(row["returned_at"]), field="returned_at")
        )
        entry["started"] += 1
        entry["customers"].add(int(row["customer_id"]))
        if returned is not None and returned < end:
            entry["completed"] += 1
        entry["seconds"] += max(0, int((min(returned or end, end) - checked_out).total_seconds()))

    money: dict[int, dict[str, int]] = {}
    total_charges = 0
    out_of_scope = 0
    charge_lines = store.fetch_all(
        "SELECT ch.id AS charge_id, ch.amount_cents, a.id AS asset_id, "
        "d.code AS depot_code, a.code AS asset_code FROM charges ch "
        "JOIN rentals rn ON rn.id = ch.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rn.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? ORDER BY ch.id, d.code, a.code",
        (start_text, end_text),
    )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in charge_lines:
        grouped.setdefault(int(row["charge_id"]), []).append(row)
    for rows in grouped.values():
        amount = int(rows[0]["amount_cents"])
        total_charges += amount
        share, remainder = (
            divmod(amount, len(rows))
            if amount >= 0
            else (-((-amount) // len(rows)), -((-amount) % len(rows)))
        )
        for index, row in enumerate(rows):
            cents = share + (remainder if index == 0 else 0)
            asset_id = int(row["asset_id"])
            if asset_id not in scoped_ids:
                out_of_scope += cents
                continue
            bucket = money.setdefault(asset_id, {"revenue": 0, "gross": 0, "credits": 0})
            bucket["revenue"] += cents
            if cents >= 0:
                bucket["gross"] += cents
            else:
                bucket["credits"] += -cents
    unattributed_row = store.fetch_one(
        "SELECT COALESCE(SUM(ch.amount_cents), 0) AS total FROM charges ch "
        "JOIN rentals rn ON rn.id = ch.rental_id "
        "WHERE ch.created_at >= ? AND ch.created_at < ? AND NOT EXISTS "
        "(SELECT 1 FROM reservation_lines rl WHERE rl.reservation_id = rn.reservation_id)",
        (start_text, end_text),
    )
    unattributed = int(unattributed_row["total"]) if unattributed_row else 0
    total_charges += unattributed

    maintenance: dict[int, int] = {}
    for row in store.fetch_all(
        "SELECT asset_id, COALESCE(SUM(cost_cents), 0) AS total FROM maintenance_orders "
        "WHERE status = 'done' AND starts_at >= ? AND starts_at < ? GROUP BY asset_id",
        (start_text, end_text),
    ):
        if int(row["asset_id"]) in scoped_ids:
            maintenance[int(row["asset_id"])] = int(row["total"])

    return CohortData(
        assets=assets,
        intervals_by_asset=intervals_by_asset,
        hires=hires,
        money=money,
        total_charges=total_charges,
        out_of_scope=out_of_scope,
        unattributed=unattributed,
        maintenance=maintenance,
    )
