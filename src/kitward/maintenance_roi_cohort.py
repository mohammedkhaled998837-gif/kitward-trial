"""Cohort loading for the maintenance ROI report.

Selects the in-service assets for the window and accumulates their
raw figures: maintenance orders (cost, preventive/corrective split,
downtime intervals, committed open orders), hire revenue shares by
kind, and rented intervals, beside per-kind and per-month buckets.
Validation and report assembly live in ``maintenance_roi``; scoring
in ``maintenance_roi_scoring``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.maintenance_roi_scoring import blank
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass(frozen=True)
class CohortData:
    figures: dict[int, dict[str, Any]]
    asset_rows: dict[int, dict[str, Any]]
    kind_buckets: dict[str, dict[str, Any]]
    month_buckets: dict[str, dict[str, int]]
    excluded: int


def load(
    store: Store,
    start: datetime,
    end: datetime,
    depot_filter: str | None,
    category_filter: str | None,
) -> CohortData:
    start_text, end_text = format_instant(start), format_instant(end)

    assets = _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, "
        "a.daily_rate_cents, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot_filter,
        category_filter,
    )
    figures: dict[int, dict[str, Any]] = {}
    asset_rows: dict[int, dict[str, Any]] = {}
    excluded = 0
    for asset in assets:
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

    kind_buckets: dict[str, dict[str, Any]] = {}
    month_buckets: dict[str, dict[str, int]] = {}

    def month_bucket(moment: datetime) -> dict[str, int]:
        return month_buckets.setdefault(
            moment.strftime("%Y-%m"),
            {"maintenance_cost_cents": 0, "revenue_cents": 0, "orders": 0},
        )

    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        month_bucket(cursor)
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    for order in store.fetch_all(
        "SELECT asset_id, kind, starts_at, ends_at, status, cost_cents "
        "FROM maintenance_orders WHERE starts_at < ? AND ends_at > ? "
        "AND status != 'cancelled' ORDER BY asset_id, starts_at, id",
        (end_text, start_text),
    ):
        asset_id = int(order["asset_id"])
        if asset_id not in figures:
            continue
        bucket = figures[asset_id]
        order_start = parse_instant(str(order["starts_at"]), field="starts_at")
        order_end = parse_instant(str(order["ends_at"]), field="ends_at")
        if order["status"] == "done":
            clip_start, clip_end = max(order_start, start), min(order_end, end)
            if clip_end > clip_start:
                bucket["downtime_intervals"].append((clip_start, clip_end))
            if start <= order_start < end:
                cost = int(order["cost_cents"])
                preventive = str(order["kind"]).casefold() in plan_names.get(asset_id, set())
                bucket["orders"] += 1
                bucket["cost_cents"] += cost
                side = "preventive" if preventive else "corrective"
                bucket[f"{side}_orders"] += 1
                bucket[f"{side}_cost_cents"] += cost
                month = month_bucket(order_start)
                month["maintenance_cost_cents"] += cost
                month["orders"] += 1
                kind = kind_buckets.setdefault(
                    str(order["kind"]).casefold(),
                    {"kind": "", "orders": 0, "cost_cents": 0, "preventive_orders": 0,
                     "recorded_downtime_seconds": 0},
                )  # fmt: skip
                kind["kind"] = str(order["kind"])
                kind["orders"] += 1
                kind["cost_cents"] += cost
                kind["preventive_orders"] += 1 if preventive else 0
                kind["recorded_downtime_seconds"] += int((clip_end - clip_start).total_seconds())
        elif start <= order_start < end:
            bucket["open_orders"] += 1
            bucket["committed_cents"] += int(order["cost_cents"])

    # Charge shares split evenly, remainder to first line by asset code.
    for charge in store.fetch_all(
        "WITH lp AS (SELECT rl.reservation_id, rl.asset_id, "
        "COUNT(*) OVER (PARTITION BY rl.reservation_id) AS n, "
        "ROW_NUMBER() OVER (PARTITION BY rl.reservation_id ORDER BY a.code) AS pos "
        "FROM reservation_lines rl JOIN assets a ON a.id = rl.asset_id) "
        "SELECT lp.asset_id, c.kind, c.created_at, c.amount_cents / lp.n + "
        "CASE WHEN lp.pos = 1 THEN c.amount_cents - (c.amount_cents / lp.n) * lp.n "
        "ELSE 0 END AS share_cents FROM charges c "
        "JOIN rentals rt ON rt.id = c.rental_id JOIN lp ON lp.reservation_id = rt.reservation_id "
        "WHERE c.kind IN ('rental', 'late', 'damage') AND c.created_at >= ? AND c.created_at < ? "
        "ORDER BY lp.asset_id, c.created_at, c.id",
        (start_text, end_text),
    ):
        asset_id = int(charge["asset_id"])
        if asset_id not in figures:
            continue
        share = int(charge["share_cents"])
        figures[asset_id]["revenue_by_kind"][str(charge["kind"])] += share
        created = parse_instant(str(charge["created_at"]), field="created_at")
        month_bucket(created)["revenue_cents"] += share

    for rental in store.fetch_all(
        "SELECT rl.asset_id AS asset_id, rt.id AS rental_id, "
        "rt.checked_out_at AS checked_out_at, rt.returned_at AS returned_at "
        "FROM reservation_lines rl JOIN rentals rt ON rt.reservation_id = rl.reservation_id "
        "WHERE rt.checked_out_at < ? AND COALESCE(rt.returned_at, ?) > ?",
        (end_text, end_text, start_text),
    ):
        asset_id = int(rental["asset_id"])
        if asset_id not in figures:
            continue
        checked_out = parse_instant(str(rental["checked_out_at"]), field="checked_out_at")
        returned = (
            parse_instant(str(rental["returned_at"]), field="returned_at")
            if rental["returned_at"] is not None
            else end
        )
        clip_start, clip_end = max(checked_out, start), min(returned, end)
        if clip_end > clip_start:
            figures[asset_id]["rented_intervals"].append((clip_start, clip_end))
            figures[asset_id]["rental_ids"].add(int(rental["rental_id"]))

    return CohortData(
        figures=figures,
        asset_rows=asset_rows,
        kind_buckets=kind_buckets,
        month_buckets=month_buckets,
        excluded=excluded,
    )
