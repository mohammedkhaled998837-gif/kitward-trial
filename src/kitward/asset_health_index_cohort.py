"""Asset health index cohort loading.

The selected asset register plus the evidence grouped by asset id:
inspections, claims, open maintenance orders and active service
plans. Read-only; bound parameters throughout.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.asset_report_support import grouped_by_asset as _grouped
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.store import Store


@dataclass(frozen=True)
class CohortData:
    assets: list[dict[str, Any]]
    inspections: dict[int, list[dict[str, Any]]]
    claims: dict[int, list[dict[str, Any]]]
    orders: dict[int, list[dict[str, Any]]]
    plans: dict[int, list[dict[str, Any]]]


def load(store: Store, depot: str | None, category: str | None) -> CohortData:
    assets = _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, "
        "a.replacement_cents, a.meter_hours, a.service_interval_hours, "
        "a.last_service_meter, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot,
        category,
    )
    inspections = _grouped(
        store.fetch_all(
            "SELECT asset_id, result, damage_cents, created_at FROM inspections "
            "ORDER BY asset_id, created_at, id"
        )
    )
    claims = _grouped(
        store.fetch_all(
            "SELECT asset_id, status, claimed_cents, assessed_cents, created_at "
            "FROM claims ORDER BY asset_id, created_at, id"
        )
    )
    orders = _grouped(
        store.fetch_all(
            "SELECT asset_id, status, starts_at, ends_at, created_at FROM maintenance_orders "
            "WHERE status IN ('scheduled', 'in_progress') ORDER BY asset_id, starts_at, id"
        )
    )
    plans = _grouped(
        store.fetch_all(
            "SELECT asset_id, interval_days, interval_meter, last_done_at, last_meter, "
            "created_at FROM service_plans WHERE active = 1 ORDER BY asset_id, id"
        )
    )
    return CohortData(
        assets=assets, inspections=inspections, claims=claims, orders=orders, plans=plans
    )
