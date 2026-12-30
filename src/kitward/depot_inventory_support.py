"""Support layer for the depot inventory report.

Boundary checks for the evaluation instant and the asset-list cap,
exact half-away-from-zero presentation, the depot/category register
check, and the pile shaping the report accumulates into. The report
itself lives in ``depot_inventory``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import markers
from kitward.depot_capacity_utilization_pools import require_registered as require_registered
from kitward.errors import ValidationError
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str


def evaluation_instant(as_of: Instant | None) -> datetime:
    # parse_instant truncates fractional seconds in text; refuse them
    # first so truncation can never move an asset across a boundary.
    if isinstance(as_of, str) and "." in as_of:
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    if isinstance(as_of, datetime) and as_of.utcoffset() is None:
        raise ValidationError("as_of must carry a UTC offset", code="bad_time")
    return markers.stored_moment(as_of, field="as_of")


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
