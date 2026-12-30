"""Cohort loading for asset lifecycle cost: scope and whole-life figures."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.asset_report_support import merged_seconds
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = ["CohortData", "load"]


@dataclass(frozen=True)
class CohortData:
    """Everything the lifecycle cost report reads, loaded in one pass."""

    rows: list[dict[str, Any]]
    maintenance: dict[int, dict[str, int]]
    booked_seconds: dict[int, int]
    hires: dict[int, int]
    revenue: dict[int, int]
    unattributed_cents: int
    total_charges_cents: int
    excluded_count: int
    excluded_cents: int


def split(amount: int, lines: int) -> tuple[int, int]:
    """Per-line share and sign-carrying remainder, truncating to zero."""
    share = abs(amount) // lines
    share = -share if amount < 0 else share
    return share, amount - share * lines


def load(
    store: Store,
    moment: datetime,
    depot_filter: str | None,
    category_filter: str | None,
) -> CohortData:
    """Load the scoped assets and their whole-life figures at ``moment``."""
    rows = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.replacement_cents, "
        "a.created_at, d.code AS depot_code, c.code AS category_code",
    )
    in_scope: list[dict[str, Any]] = []
    excluded_count = 0
    excluded_cents = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded_count += 1
            excluded_cents += int(row["replacement_cents"])
            continue
        if depot_filter is not None and row["depot_code"] != depot_filter:
            continue
        if category_filter is not None and row["category_code"] != category_filter:
            continue
        in_scope.append(row)
    scope_ids = {int(row["id"]) for row in in_scope}
    in_service = {
        int(row["id"]): parse_instant(str(row["created_at"]), field="created_at")
        for row in in_scope
    }

    keys = ("done_orders", "done_cents", "open_orders", "open_cents", "downtime_seconds")
    maintenance = {asset_id: dict.fromkeys(keys, 0) for asset_id in scope_ids}
    downtime_blocks: dict[int, list[tuple[datetime, datetime]]] = {i: [] for i in scope_ids}
    for order in store.fetch_all(
        "SELECT asset_id, starts_at, ends_at, status, cost_cents "
        "FROM maintenance_orders ORDER BY asset_id, starts_at, id"
    ):
        asset_id = int(order["asset_id"])
        if asset_id not in scope_ids:
            continue
        starts = parse_instant(str(order["starts_at"]))
        if order["status"] == "done" and starts <= moment:
            maintenance[asset_id]["done_orders"] += 1
            maintenance[asset_id]["done_cents"] += int(order["cost_cents"])
        elif order["status"] in ("scheduled", "in_progress"):
            maintenance[asset_id]["open_orders"] += 1
            maintenance[asset_id]["open_cents"] += int(order["cost_cents"])
        if order["status"] in ("done", "in_progress"):
            block_start = max(starts, in_service[asset_id])
            block_end = min(parse_instant(str(order["ends_at"])), moment)
            if block_end > block_start:
                downtime_blocks[asset_id].append((block_start, block_end))
    for asset_id, blocks in downtime_blocks.items():
        maintenance[asset_id]["downtime_seconds"] = merged_seconds(blocks)

    booked_blocks: dict[int, list[tuple[datetime, datetime]]] = {i: [] for i in scope_ids}
    for line in store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at FROM reservation_lines rl "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled')"
    ):
        asset_id = int(line["asset_id"])
        if asset_id not in scope_ids:
            continue
        block_start = max(parse_instant(str(line["starts_at"])), in_service[asset_id])
        block_end = min(parse_instant(str(line["ends_at"])), moment)
        if block_end > block_start:
            booked_blocks[asset_id].append((block_start, block_end))
    booked_seconds = {
        asset_id: merged_seconds(blocks) for asset_id, blocks in booked_blocks.items()
    }

    hires: dict[int, int] = dict.fromkeys(scope_ids, 0)
    for rental in store.fetch_all(
        "SELECT rl.asset_id FROM rentals rt "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "WHERE rt.checked_out_at <= ?",
        (format_instant(moment),),
    ):
        asset_id = int(rental["asset_id"])
        if asset_id in hires:
            hires[asset_id] += 1

    # Revenue attribution needs every line of a rental to split
    # exactly, even lines outside the filtered scope.
    lines_by_reservation: dict[int, list[tuple[str, str, int]]] = {}
    for line in store.fetch_all(
        "SELECT rl.reservation_id, rl.asset_id, a.code AS asset_code, "
        "d.code AS depot_code FROM reservation_lines rl "
        "JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id"
    ):
        lines_by_reservation.setdefault(int(line["reservation_id"]), []).append(
            (str(line["depot_code"]), str(line["asset_code"]), int(line["asset_id"]))
        )
    for lines in lines_by_reservation.values():
        lines.sort()
    revenue: dict[int, int] = dict.fromkeys(scope_ids, 0)
    unattributed_cents = 0
    total_charges_cents = 0
    for charge in store.fetch_all(
        "SELECT rt.reservation_id, ch.amount_cents FROM charges ch "
        "JOIN rentals rt ON rt.id = ch.rental_id WHERE ch.created_at <= ?",
        (format_instant(moment),),
    ):
        amount = int(charge["amount_cents"])
        total_charges_cents += amount
        lines = lines_by_reservation.get(int(charge["reservation_id"]), [])
        if not lines:
            unattributed_cents += amount
            continue
        share, remainder = split(amount, len(lines))
        for index, (_depot, _code, asset_id) in enumerate(lines):
            if asset_id in revenue:
                revenue[asset_id] += share + (remainder if index == 0 else 0)

    return CohortData(
        rows=in_scope,
        maintenance=maintenance,
        booked_seconds=booked_seconds,
        hires=hires,
        revenue=revenue,
        unattributed_cents=unattributed_cents,
        total_charges_cents=total_charges_cents,
        excluded_count=excluded_count,
        excluded_cents=excluded_cents,
    )
