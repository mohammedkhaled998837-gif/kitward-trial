"""Cohort loading for the maintenance effectiveness report.

Selects the assets in service before the window end (under the
depot/category filters), classifies their orders preventive or
corrective against service-plan names, and accumulates the cohort
figures per asset, kind and month: planned share inputs, first-time
fix judged only when the repeat window closes inside the report
window, and repeat failures against the nearest earlier done order.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.maintenance_effectiveness_scoring import blank
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass(frozen=True)
class CohortData:
    """Accumulated effectiveness figures and the rows behind them."""

    figures: dict[int, dict[str, Any]]
    asset_rows: dict[int, dict[str, Any]]
    kind_buckets: dict[str, dict[str, Any]]
    month_buckets: dict[str, dict[str, Any]]
    excluded: int


def load(
    store: Store, start: datetime, end: datetime, repeat: timedelta,
    depot_filter: str | None, category_filter: str | None,
) -> CohortData:  # fmt: skip
    """Load and accumulate the cohort for one report window."""
    end_text = format_instant(end)
    figures: dict[int, dict[str, Any]] = {}
    asset_rows: dict[int, dict[str, Any]] = {}
    excluded = 0
    for asset in _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, a.created_at, "
        "d.code AS depot_code, c.code AS category_code",
        depot_filter,
        category_filter,
    ):
        registered = parse_instant(str(asset["created_at"]), field="created_at")
        if registered >= end:
            excluded += 1
            continue
        asset_id = int(asset["id"])
        bucket = blank()
        bucket["exposure_seconds"] = int((end - max(registered, start)).total_seconds())
        figures[asset_id] = bucket
        asset_rows[asset_id] = asset

    plan_names: dict[int, set[str]] = {}
    for plan in store.fetch_all("SELECT asset_id, name FROM service_plans"):
        plan_names.setdefault(int(plan["asset_id"]), set()).add(str(plan["name"]).casefold())

    # Every order that can judge or be judged: cohort orders start in
    # the window, repeat predecessors may end before it, and follow-up
    # corrective work is only read up to the window end (censoring).
    orders_by_asset: dict[int, list[dict[str, Any]]] = {}
    for order in store.fetch_all(
        "SELECT id, asset_id, kind, starts_at, ends_at, status, cost_cents "
        "FROM maintenance_orders WHERE starts_at < ? AND ends_at > ? "
        "ORDER BY asset_id, starts_at, id",
        (end_text, format_instant(start - repeat)),
    ):
        asset_id = int(order["asset_id"])
        if asset_id not in figures:
            continue
        order_start = parse_instant(str(order["starts_at"]), field="starts_at")
        order_end = parse_instant(str(order["ends_at"]), field="ends_at")
        preventive = str(order["kind"]).casefold() in plan_names.get(asset_id, set())
        orders_by_asset.setdefault(asset_id, []).append({
            "id": int(order["id"]), "kind": str(order["kind"]),
            "starts_at": order_start, "ends_at": order_end,
            "status": str(order["status"]), "cost_cents": int(order["cost_cents"]),
            "preventive": preventive,
        })  # fmt: skip
        if order["status"] == "done":
            clip_start, clip_end = max(order_start, start), min(order_end, end)
            if clip_end > clip_start:
                figures[asset_id]["clipped_intervals"].append((clip_start, clip_end))

    kind_buckets: dict[str, dict[str, Any]] = {}
    month_buckets: dict[str, dict[str, Any]] = {}
    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        month_buckets.setdefault(cursor.strftime("%Y-%m"), blank())
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    for asset_id, orders in orders_by_asset.items():
        bucket = figures[asset_id]
        corrective_starts = [
            (o["starts_at"], o["id"])
            for o in orders
            if not o["preventive"] and o["status"] in ("done", "in_progress")
        ]
        done_ends = sorted((o["ends_at"], o["id"]) for o in orders if o["status"] == "done")
        for order in orders:
            if not start <= order["starts_at"] < end:
                continue
            if order["status"] in ("scheduled", "in_progress"):
                bucket["open_orders"] += 1
                continue
            if order["status"] == "cancelled":
                bucket["cancelled_orders"] += 1
                continue
            if order["status"] != "done":
                continue
            side = "preventive" if order["preventive"] else "corrective"
            duration = max(int((order["ends_at"] - order["starts_at"]).total_seconds()), 0)
            month = month_buckets[order["starts_at"].strftime("%Y-%m")]
            kind = kind_buckets.setdefault(order["kind"].casefold(), blank())
            kind["kind"] = order["kind"]
            kind["preventive"] = order["preventive"]
            for target in (bucket, month, kind):
                target["orders"] += 1
                target[f"{side}_orders"] += 1
                target["cost_cents"] += order["cost_cents"]
                target[f"{side}_cost_cents"] += order["cost_cents"]
                target["downtime_seconds"] += duration
                target[f"{side}_downtime_seconds"] += duration
            if order["ends_at"] + repeat <= end:
                fixed = not any(
                    order["ends_at"] <= moment <= order["ends_at"] + repeat
                    for moment, other_id in corrective_starts
                    if other_id != order["id"]
                )
                for target in (bucket, month, kind):
                    target["judged_orders"] += 1
                    target["first_time_fix_orders"] += 1 if fixed else 0
            else:
                for target in (bucket, month, kind):
                    target["unjudged_orders"] += 1
            if not order["preventive"]:
                prior = [
                    ended
                    for ended, other_id in done_ends
                    if other_id != order["id"] and ended <= order["starts_at"]
                ]
                if prior and order["starts_at"] - prior[-1] <= repeat:
                    gap = int((order["starts_at"] - prior[-1]).total_seconds())
                    for target in (bucket, month, kind):
                        target["repeat_orders"] += 1
                        target["repeat_gap_seconds"] += gap

    return CohortData(
        figures=figures, asset_rows=asset_rows, kind_buckets=kind_buckets,
        month_buckets=month_buckets, excluded=excluded,
    )  # fmt: skip
