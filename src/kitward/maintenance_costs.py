"""Maintenance cost analysis per asset and category.

One read-only report over a half-open window ``[starts_at, ends_at)``
answering what upkeep cost, how long assets were down, what each meter
hour cost to support, which failures keep coming back, and how the
bill compares with the rental revenue the same assets earned.

Attribution rules, chosen so back-to-back windows never double count
and every figure reconciles with the reports beside this one:

- Maintenance cost counts ``done`` orders *starting* in the window at
  their final recorded cost, the same rule as the depot budget and
  depot profit reports. An order that starts in the window counts in
  full even when it finishes after ``ends_at``; its downtime is the
  part of its window inside the report window, clipped at
  ``ends_at``. Overlapping done orders on one asset (which the
  scheduling rules should prevent) have their downtime summed as
  recorded, so the downtime share can exceed 100% rather than hiding
  the clash, matching the utilization report.
- Scheduled and in-progress orders starting in the window are not
  spend yet; they are reported as ``open_orders`` and
  ``committed_cents``. Cancelled orders count nowhere.
- Meter hours are the sum of ``delta_hours`` over meter readings
  recorded in the window. The meter log is the only source: an asset
  with no readings in the window reports zero hours and a ``None``
  cost per meter hour rather than a rate invented from its lifetime
  meter. Record readings (``meter record``) to make the rate real.
- Rental revenue is ``rental`` charges created in the window, split
  evenly across each rental's reservation lines with remainder cents
  to the first line by asset code, exactly as in
  :func:`kitward.asset_reports.asset_roi`, so the asset figures sum
  back to the window's rental charges to the cent. Late, damage,
  cleaning, delivery and other charges are excluded: the comparison
  is upkeep against hire income, not against pass-throughs.
- A done order is a *repeat failure* when the previous done order of
  the same kind on the same asset started within
  ``repeat_window_days`` before it. Kinds match case-insensitively,
  so ``Hydraulic leak`` and ``hydraulic leak`` are one failure mode.
  The previous order may predate the window; only repeats whose own
  start falls in the window are counted.

Category and total rows sum the asset figures and recompute every
ratio from those sums, never by averaging asset ratios; their
downtime share is downtime over the fleet-time in the window (window
length times asset count), and their ``rental_count`` counts
asset-rental pairs, so a rental spanning two assets counts once per
asset. Assets with
no activity in the window still appear, zero-filled, so a quiet asset
is visible rather than missing. Ratios that would divide by zero (no
meter hours, no revenue, no orders) are ``None``, not fabricated.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.errors import ValidationError
from kitward.maintenance_costs_data import _assets as _assets
from kitward.maintenance_costs_data import _done_orders as _done_orders
from kitward.maintenance_costs_data import _meter_hours as _meter_hours
from kitward.maintenance_costs_data import _open_orders as _open_orders
from kitward.maintenance_costs_data import _rental_revenue as _rental_revenue
from kitward.maintenance_costs_support import DEFAULT_REPEAT_WINDOW_DAYS
from kitward.maintenance_costs_support import Instant as Instant
from kitward.maintenance_costs_support import absorb as _absorb
from kitward.maintenance_costs_support import blank as _blank
from kitward.maintenance_costs_support import finish as _finish
from kitward.maintenance_costs_support import instant as _instant
from kitward.maintenance_costs_support import stored as _stored
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_int

__all__ = [
    "DEFAULT_REPEAT_WINDOW_DAYS",
    "Instant",
    "maintenance_cost_report",
    "maintenance_cost_rows",
]


def maintenance_cost_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    asset_code: str | None = None,
    category_code: str | None = None,
    repeat_window_days: int = DEFAULT_REPEAT_WINDOW_DAYS,
) -> dict[str, Any]:
    """Maintenance cost, downtime, repeats and revenue cover per asset.

    ``asset_code`` and ``category_code`` narrow the fleet; naming one
    that does not exist is a typed error, while a real asset outside a
    real category simply yields no rows. Assets are ordered by
    maintenance cost descending, then code; categories likewise.
    Read-only.
    """
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    repeat_days = require_int(
        repeat_window_days, field="repeat_window_days", minimum=1, maximum=3650
    )
    start_text, end_text = format_instant(start), format_instant(end)
    window_seconds = int((end - start).total_seconds())
    assets = _assets(store, asset_code, category_code)
    wanted = {int(asset["id"]) for asset in assets}
    figures = {int(asset["id"]): _blank() for asset in assets}

    lookback = format_instant(start - timedelta(days=repeat_days))
    previous: dict[tuple[int, str], datetime] = {}
    for order in _done_orders(store, lookback, end_text):
        asset_id = int(order["asset_id"])
        if asset_id not in wanted:
            continue
        kind = str(order["kind"])
        key = (asset_id, kind.casefold())
        order_start = _stored(str(order["starts_at"]))
        is_repeat = key in previous and order_start - previous[key] <= timedelta(days=repeat_days)
        previous[key] = order_start
        if order_start < start:
            continue
        bucket = figures[asset_id]
        downtime = int((min(_stored(str(order["ends_at"])), end) - order_start).total_seconds())
        bucket["maintenance_orders"] += 1
        bucket["maintenance_cost_cents"] += int(order["cost_cents"])
        bucket["downtime_seconds"] += downtime
        bucket["repeat_failures"] += 1 if is_repeat else 0
        entry = bucket["kinds"].setdefault(
            kind.casefold(),
            {
                "kind": kind,
                "orders": 0,
                "cost_cents": 0,
                "downtime_seconds": 0,
                "repeat_failures": 0,
            },
        )
        entry["kind"] = kind
        entry["orders"] += 1
        entry["cost_cents"] += int(order["cost_cents"])
        entry["downtime_seconds"] += downtime
        entry["repeat_failures"] += 1 if is_repeat else 0

    for asset_id, open_figures in _open_orders(store, start_text, end_text).items():
        if asset_id in figures:
            figures[asset_id]["open_orders"] = open_figures["open_orders"]
            figures[asset_id]["committed_cents"] = open_figures["committed_cents"]
    for asset_id, meter in _meter_hours(store, start_text, end_text).items():
        if asset_id in figures:
            figures[asset_id]["meter_hours"] = meter["hours"]
            figures[asset_id]["meter_readings"] = meter["readings"]
    for asset_id, revenue in _rental_revenue(store, start_text, end_text).items():
        if asset_id in figures:
            figures[asset_id]["rental_count"] = revenue["rental_count"]
            figures[asset_id]["rental_revenue_cents"] = revenue["revenue_cents"]

    asset_rows: list[dict[str, Any]] = []
    category_buckets: dict[str, dict[str, Any]] = {}
    category_assets: dict[str, int] = {}
    category_repeats: dict[str, int] = {}
    totals = _blank()
    for asset in assets:
        raw = figures[int(asset["id"])]
        asset_rows.append(
            {
                "asset_code": asset["code"],
                "name": asset["name"],
                "category_code": asset["category_code"],
                "depot_code": asset["depot_code"],
                "status": asset["status"],
                **_finish(raw, window_seconds),
            }
        )
        category = str(asset["category_code"])
        bucket = category_buckets.setdefault(category, _blank())
        _absorb(bucket, raw)
        _absorb(totals, raw)
        category_assets[category] = category_assets.get(category, 0) + 1
        if raw["repeat_failures"]:
            category_repeats[category] = category_repeats.get(category, 0) + 1
    asset_rows.sort(key=lambda row: (-row["maintenance_cost_cents"], row["asset_code"]))

    category_rows = [
        {
            "category_code": category,
            "asset_count": category_assets[category],
            "assets_with_repeats": category_repeats.get(category, 0),
            **_finish(bucket, window_seconds, category_assets[category]),
        }
        for category, bucket in category_buckets.items()
    ]
    category_rows.sort(key=lambda row: (-row["maintenance_cost_cents"], row["category_code"]))

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "repeat_window_days": repeat_days,
        "asset_code": asset_code,
        "category_code": category_code,
        "assets": asset_rows,
        "categories": category_rows,
        "totals": {
            "asset_count": len(asset_rows),
            "assets_with_repeats": sum(1 for row in asset_rows if row["has_repeat_failure"]),
            **_finish(totals, window_seconds, len(asset_rows)),
        },
    }


def maintenance_cost_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per asset for CSV or table output.

    A mapping that did not come from :func:`maintenance_cost_report`
    is refused rather than guessed at.
    """
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list):
        raise ValidationError("report must come from maintenance_cost_report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for asset in assets:
        if not isinstance(asset, Mapping) or "maintenance_cost_cents" not in asset:
            raise ValidationError(
                "report must come from maintenance_cost_report", code="bad_report"
            )
        rows.append(
            {
                "asset_code": asset["asset_code"],
                "category_code": asset["category_code"],
                "depot_code": asset["depot_code"],
                "maintenance_orders": asset["maintenance_orders"],
                "maintenance_cost_cents": asset["maintenance_cost_cents"],
                "cost_per_meter_hour_cents": asset["cost_per_meter_hour_cents"],
                "downtime_days": asset["downtime_days"],
                "downtime_percent": asset["downtime_percent"],
                "meter_hours": asset["meter_hours"],
                "rental_revenue_cents": asset["rental_revenue_cents"],
                "net_cents": asset["net_cents"],
                "cost_to_revenue_percent": asset["cost_to_revenue_percent"],
                "repeat_failures": asset["repeat_failures"],
                "open_orders": asset["open_orders"],
                "committed_cents": asset["committed_cents"],
            }
        )
    return rows
