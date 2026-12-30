"""Register loading for the forward capacity plan.

Depot/category selection, rentable assets, live transfers,
maintenance downtime, committed and waitlisted demand, outstanding
purchase orders and category replacement averages for
``capacity_planning``; the report module keeps validation and
assembly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.capacity_planning_support import RENTABLE, WEEK, merged, orders, overlap, selected
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass
class PlanData:
    depots: list[dict[str, Any]]
    categories: list[dict[str, Any]]
    assets: list[dict[str, Any]]
    supply: dict[tuple[int, int], list[int]]
    effective: dict[tuple[int, int], list[int]]
    committed: dict[tuple[int, int], list[list[tuple[datetime, datetime]]]]
    waitlisted: dict[tuple[int, int], list[list[tuple[datetime, datetime]]]]
    purchase: dict[int, dict[str, Any]]
    category_average: dict[int, Fraction | None]
    overdue_transfers: int


def load(
    store: Store,
    *,
    start: datetime,
    end: datetime,
    week_starts: list[datetime],
    horizon: int,
    depot_code: str | None,
    category_code: str | None,
) -> PlanData:
    depots = selected(
        store.fetch_all("SELECT id, code FROM depots ORDER BY code"), depot_code, "depot"
    )
    categories = selected(
        store.fetch_all("SELECT id, code FROM categories ORDER BY code"), category_code, "category"
    )
    depot_ids = {int(row["id"]) for row in depots}
    category_ids = {int(row["id"]) for row in categories}
    assets = [
        row
        for row in store.fetch_all(
            "SELECT id, depot_id, category_id, status, replacement_cents FROM assets"
        )
        if int(row["depot_id"]) in depot_ids and int(row["category_id"]) in category_ids
    ]
    asset_by_id = {int(row["id"]): row for row in assets}
    start_text, end_text = format_instant(start), format_instant(end)
    bounds = (end_text, start_text)
    transfers: dict[int, list[dict[str, Any]]] = {}
    overdue_transfers = 0
    for row in store.fetch_all(
        "SELECT asset_id, to_depot_id, starts_at, ends_at FROM transfers "
        "WHERE status IN ('planned', 'in_transit') AND starts_at < ? "
        "ORDER BY asset_id, starts_at, id",
        (end_text,),
    ):
        if int(row["asset_id"]) in asset_by_id:
            transfers.setdefault(int(row["asset_id"]), []).append(row)
            overdue_transfers += parse_instant(str(row["ends_at"])) <= start
    maintenance: dict[int, list[tuple[datetime, datetime]]] = {}
    for row in store.fetch_all(
        "SELECT asset_id, starts_at, ends_at FROM maintenance_orders "
        "WHERE status IN ('scheduled', 'in_progress') AND starts_at < ? AND ends_at > ?",
        bounds,
    ):
        if int(row["asset_id"]) in asset_by_id:
            maintenance.setdefault(int(row["asset_id"]), []).append(
                (parse_instant(str(row["starts_at"])), parse_instant(str(row["ends_at"])))
            )
    supply: dict[tuple[int, int], list[int]] = {}
    effective: dict[tuple[int, int], list[int]] = {}
    committed: dict[tuple[int, int], list[list[tuple[datetime, datetime]]]] = {}
    waitlisted: dict[tuple[int, int], list[list[tuple[datetime, datetime]]]] = {}

    def cell_weeks(table: dict[Any, Any], cell: tuple[int, int], factory: Any) -> Any:
        return table.setdefault(cell, [factory() for _ in range(horizon)])

    for asset in assets:
        cell = (int(asset["depot_id"]), int(asset["category_id"]))
        cell_weeks(supply, cell, int)
        if asset["status"] not in RENTABLE:
            continue
        segments: list[tuple[int, datetime, datetime]] = []
        cursor, depot_id = start, int(asset["depot_id"])
        for transfer in transfers.get(int(asset["id"]), []):
            t_start = parse_instant(str(transfer["starts_at"]))
            t_end = parse_instant(str(transfer["ends_at"]))
            if t_end <= start:
                depot_id = int(transfer["to_depot_id"])
                continue
            if t_start > cursor:
                segments.append((depot_id, cursor, min(t_start, end)))
            cursor, depot_id = max(cursor, t_end), int(transfer["to_depot_id"])
            if cursor >= end:
                break
        if cursor < end:
            segments.append((depot_id, cursor, end))
        downtime = merged(maintenance.get(int(asset["id"]), []))
        for seg_depot, seg_start, seg_end in segments:
            if seg_depot not in depot_ids:
                continue
            seg_cell = (seg_depot, int(asset["category_id"]))
            gross = cell_weeks(supply, seg_cell, int)
            net = cell_weeks(effective, seg_cell, int)
            for index, week_start in enumerate(week_starts):
                seconds = overlap(seg_start, seg_end, week_start, week_start + WEEK)
                if seconds:
                    lost = sum(
                        overlap(max(seg_start, d0), min(seg_end, d1), week_start, week_start + WEEK)
                        for d0, d1 in downtime
                    )
                    gross[index] += seconds
                    net[index] += seconds - lost
    for row in store.fetch_all(
        "SELECT rl.asset_id, r.starts_at, r.ends_at, r.status AS kind "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') "
        "AND r.starts_at < ? AND r.ends_at > ? "
        "UNION ALL SELECT asset_id, starts_at, ends_at, 'waiting' FROM waitlist_entries "
        "WHERE status = 'waiting' AND starts_at < ? AND ends_at > ?",
        (*bounds, *bounds),
    ):
        found = asset_by_id.get(int(row["asset_id"]))
        if found is None:
            continue
        cell = (int(found["depot_id"]), int(found["category_id"]))
        low = max(start, parse_instant(str(row["starts_at"])))
        high = min(end, parse_instant(str(row["ends_at"])))
        demand_weeks = cell_weeks(waitlisted if row["kind"] == "waiting" else committed, cell, list)
        for index, week_start in enumerate(week_starts):
            piece = (max(low, week_start), min(high, week_start + WEEK))
            if piece[1] > piece[0]:
                demand_weeks[index].append(piece)
    purchase: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT pol.category_id, pol.quantity, pol.received_quantity, "
        "pol.unit_cost_cents, po.expected_at FROM purchase_order_lines pol "
        "JOIN purchase_orders po ON po.id = pol.po_id "
        "WHERE po.status IN ('placed', 'partially_received') "
        "AND pol.received_quantity < pol.quantity"
    ):
        if int(row["category_id"]) not in category_ids:
            continue
        entry = purchase.setdefault(int(row["category_id"]), orders(horizon))
        units = int(row["quantity"]) - int(row["received_quantity"])
        if row["expected_at"] is None:
            entry["undated"] += units
            continue
        expected = parse_instant(str(row["expected_at"]))
        if expected >= end:
            entry["after_horizon"] += units
            continue
        entry["cost_cents"] += units * int(row["unit_cost_cents"])
        if expected < start:
            entry["overdue"] += units
            entry["by_week"][0] += units
        else:
            entry["by_week"][(expected - start).days // 7] += units
    category_average: dict[int, Fraction | None] = {}
    for category in categories:
        values = [
            int(a["replacement_cents"])
            for a in assets
            if int(a["category_id"]) == int(category["id"]) and a["status"] in RENTABLE
        ]
        category_average[int(category["id"])] = (
            Fraction(sum(values), len(values)) if values else None
        )
    return PlanData(
        depots=depots,
        categories=categories,
        assets=assets,
        supply=supply,
        effective=effective,
        committed=committed,
        waitlisted=waitlisted,
        purchase=purchase,
        category_average=category_average,
        overdue_transfers=overdue_transfers,
    )
