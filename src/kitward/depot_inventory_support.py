"""Support layer for the depot inventory report.

Boundary checks for the evaluation instant and the asset-list cap,
exact half-away-from-zero presentation, the depot/category register
check, and the pile shaping the report accumulates into. The report
itself lives in ``depot_inventory``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.markers import evaluation_instant_fn
from kitward.timeparse import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

evaluation_instant = evaluation_instant_fn("as_of must carry a UTC offset")


def blank_pile() -> dict[str, int]:
    return {"count": 0, "replacement_cents": 0, "daily_rate_cents": 0}


def add(pile: dict[str, int], asset: Mapping[str, Any]) -> None:
    pile["count"] += 1
    pile["replacement_cents"] += int(asset["replacement_cents"])
    pile["daily_rate_cents"] += int(asset["daily_rate_cents"])


def depot_row(depot: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "code": str(depot["code"]),
        "name": str(depot["name"]),
        "active": bool(depot["active"]),
        "homed": blank_pile(),
        "on_hand": blank_pile(),
        "out_on_hire": blank_pile(),
        "in_transit_out": blank_pile(),
        "inbound": blank_pile(),
        "planned_inbound": blank_pile(),
        "planned_outbound": blank_pile(),
        "on_hand_available": blank_pile(),
        "on_hand_maintenance": blank_pile(),
        "overdue_out_count": 0,
        "overdue_transit_count": 0,
        "by_category": {},
    }
