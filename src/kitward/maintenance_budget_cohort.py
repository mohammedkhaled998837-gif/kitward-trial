"""Cohort loading for category maintenance budgets.

Orders starting in the half-open window are read once and accumulated
into per-category, per-depot, per-kind and per-asset buckets, split
preventive against corrective by service-plan name for the same asset;
``maintenance_budget`` assembles the report from these buckets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.maintenance_budget_lines import blank
from kitward.store import Store


@dataclass(frozen=True)
class CohortData:
    """Window orders accumulated by category, depot, kind and asset."""

    by_category: dict[str, dict[str, int]]
    by_depot: dict[str, dict[str, int]]
    by_kind: dict[str, dict[str, Any]]
    by_asset: dict[str, dict[str, Any]]


def load(store: Store, start_text: str, end_text: str) -> CohortData:
    """Accumulate window orders into the four bucket mappings."""
    plan_names: dict[int, set[str]] = {}
    for plan in store.fetch_all("SELECT asset_id, name FROM service_plans"):
        plan_names.setdefault(int(plan["asset_id"]), set()).add(str(plan["name"]).casefold())

    orders = store.fetch_all(
        "SELECT mo.asset_id AS asset_id, mo.kind AS kind, mo.starts_at AS starts_at, "
        "mo.status AS status, mo.cost_cents AS cost_cents, a.code AS asset_code, "
        "c.code AS category_code, d.code AS depot_code "
        "FROM maintenance_orders mo JOIN assets a ON a.id = mo.asset_id "
        "JOIN categories c ON c.id = a.category_id JOIN depots d ON d.id = a.depot_id "
        "WHERE mo.starts_at >= ? AND mo.starts_at < ? ORDER BY mo.starts_at, mo.id",
        (start_text, end_text),
    )

    by_category: dict[str, dict[str, int]] = {}
    by_depot: dict[str, dict[str, int]] = {}
    by_kind: dict[str, dict[str, Any]] = {}
    by_asset: dict[str, dict[str, Any]] = {}
    for order in orders:
        category = str(order["category_code"])
        depot = str(order["depot_code"])
        kind = str(order["kind"])
        status = str(order["status"])
        cost = int(order["cost_cents"])
        preventive = kind.casefold() in plan_names.get(int(order["asset_id"]), set())
        component = "preventive" if preventive else "corrective"
        buckets = (by_category.setdefault(category, blank()), by_depot.setdefault(depot, blank()))
        asset = by_asset.setdefault(
            str(order["asset_code"]),
            {"category_code": category, "depot_code": depot, **blank()},
        )
        kind_row = by_kind.setdefault(
            kind.casefold(), {"kind": kind, "preventive": preventive, **blank()}
        )
        for bucket in (*buckets, asset, kind_row):
            if status == "done":
                bucket[f"{component}_cents"] += cost
                bucket[f"{component}_orders"] += 1
            elif status in ("scheduled", "in_progress"):
                bucket[f"{component}_committed_cents"] += cost
                bucket["open_orders"] += 1
            else:
                bucket["cancelled_orders"] += 1
    return CohortData(
        by_category=by_category, by_depot=by_depot, by_kind=by_kind, by_asset=by_asset
    )
