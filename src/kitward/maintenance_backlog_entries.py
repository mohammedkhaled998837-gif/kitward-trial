"""Maintenance backlog entries: one order row judged and scored.

Split from :mod:`kitward.maintenance_backlog` at the entry seam:
the report module loads the order book and assembles totals and
rollups, while this module turns each loaded row into a backlog
entry — state, waiting age, overdue figure and the exact priority
score with its points breakdown — or names the exclusion counter
the row belongs to. Ranking lives here too, beside the score it
orders by.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.maintenance_backlog_support import SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.maintenance_backlog_support import STATE_POINTS as _STATE_POINTS
from kitward.maintenance_backlog_support import band as _band
from kitward.maintenance_backlog_support import bucket as _bucket
from kitward.timeparse import parse_instant

__all__ = ["judge_row", "rank_entries"]


def judge_row(row: Mapping[str, Any], moment: datetime) -> tuple[dict[str, Any] | None, str | None]:
    """One order row as a backlog entry, or its exclusion counter.

    Returns ``(entry, None)`` for an open order that existed at
    ``moment`` and ``(None, counter)`` otherwise, where ``counter``
    is ``not_yet_created_count``, ``done_count`` or
    ``cancelled_count`` — nothing is silently dropped.
    """
    created = parse_instant(str(row["created_at"]), field="created_at")
    if created > moment:
        return None, "not_yet_created_count"
    status = str(row["status"])
    if status in ("done", "cancelled"):
        return None, f"{status}_count"
    starts = parse_instant(str(row["starts_at"]), field="starts_at")
    ends = parse_instant(str(row["ends_at"]), field="ends_at")
    if status == "scheduled":
        state = "scheduled_overdue" if starts <= moment else "scheduled_upcoming"
        overdue_seconds = max(int((moment - starts).total_seconds()), 0)
        due_in_seconds: int | None = (
            int((starts - moment).total_seconds()) if state == "scheduled_upcoming" else None
        )
    else:
        state = "in_progress_overrun" if ends <= moment else "in_progress"
        overdue_seconds = max(int((moment - ends).total_seconds()), 0)
        due_in_seconds = int((ends - moment).total_seconds()) if state == "in_progress" else None
    age_seconds = int((moment - created).total_seconds())
    age_days = age_seconds // _SECONDS_PER_DAY
    overdue_days = overdue_seconds // _SECONDS_PER_DAY
    interval = row["service_interval_hours"]
    since_service = int(row["meter_hours"]) - int(row["last_service_meter"])
    service_due = interval is not None and since_service >= int(interval)
    off_hire = row["asset_status"] == "maintenance"
    points = {
        "state": _STATE_POINTS[state],
        "waiting_age": min(age_days, 30),
        "overdue": min(overdue_days * 2, 40),
        "asset_off_hire": 15 if off_hire else 0,
        "service_due": 10 if service_due else 0,
    }
    score = sum(points.values())
    actionable = row["asset_status"] not in ("retired", "lost")
    entry = {
        "order_id": int(row["order_id"]),
        "asset_code": row["asset_code"],
        "asset_name": row["asset_name"],
        "asset_status": row["asset_status"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "kind": row["kind"],
        "status": status,
        "state": state,
        "actionable": actionable,
        "starts_at": row["starts_at"],
        "ends_at": row["ends_at"],
        "created_at": row["created_at"],
        "note": row["note"],
        "planned_cost_cents": int(row["cost_cents"]),
        "planned_duration_seconds": int((ends - starts).total_seconds()),
        "age_seconds": age_seconds,
        "age_days": age_days,
        "bucket": _bucket(age_days),
        "overdue_seconds": overdue_seconds,
        "overdue_days": overdue_days,
        "due_in_seconds": due_in_seconds,
        "service_due": service_due,
        "hours_since_service": since_service,
        "service_interval_hours": interval,
        "hours_remaining": (int(interval) - since_service if interval is not None else None),
        "priority_score": score,
        "priority_band": _band(score),
        "priority_points": points,
        "priority_reasons": [name for name, value in points.items() if value],
    }
    return entry, None


def rank_entries(entries: list[dict[str, Any]]) -> None:
    """Rank entries in place: score, overdue, age, then order id."""
    entries.sort(
        key=lambda entry: (
            -int(entry["priority_score"]),
            -int(entry["overdue_seconds"]),
            -int(entry["age_seconds"]),
            int(entry["order_id"]),
        )
    )
    for rank, entry in enumerate(entries, start=1):
        entry["rank"] = rank
