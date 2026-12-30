"""Maintenance scheduling assistant: feasible windows, exact conflicts.

``schedule_maintenance`` refuses a window that clashes, but it cannot say
where the work *would* fit. This module answers that question read-only:
given an asset, a duration and a search horizon, it proposes the earliest
feasible windows, and given one candidate window it lists every conflict
exactly. Nothing here writes; booking a proposal stays the caller's step
through the ordinary maintenance command, which re-checks the window
under its write transaction.

Rules, stated plainly:

- The holds are exactly the ones that block a new maintenance window
  elsewhere in Kitward (see :mod:`kitward.blocks`): ``confirmed`` and
  ``fulfilled`` reservations, ``scheduled`` and ``in_progress``
  maintenance orders, and ``planned`` and ``in_transit`` transfers.
  Drafts, cancellations, expiries, finished maintenance and received
  transfers hold nothing, so they never block a proposal. Windows are
  half-open: a proposal may start at the instant a booking ends.
- ``buffer_hours`` keeps clear space on both sides of the work: a
  proposal must not come within the buffer of any hold. The buffer does
  not apply to the horizon edges themselves, which are the caller's own
  bounds, not somebody else's hold.
- Proposals are alternatives, not a plan: they are returned earliest
  first and never overlap each other (each search resumes after the
  previous proposal plus the buffer), so any one of them can be booked
  as-is. When fewer than ``count`` windows fit, the report says so
  through ``proposal_count`` against ``requested_count`` and gives the
  largest free gap in the horizon, rather than inventing windows.
- An optional UTC workday (``workday_start_hour`` to
  ``workday_end_hour``) requires the whole window to fall inside one
  day's working hours. The hours are UTC because every stored instant
  is; a depot in another timezone converts before calling.
- ``exclude_order_id`` supports rescheduling: that one maintenance
  order's own hold is ignored, so its current window can be proposed
  back. The order must exist and belong to the asset.
- Retired and lost assets get no proposals, mirroring
  ``schedule_maintenance``; the window check still answers for them and
  reports ``serviceable`` false beside the conflicts.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from kitward.blocks import asset_by_code, require_serviceable
from kitward.errors import ValidationError
from kitward.maintenance_scheduling_support import (
    MAX_BUFFER_HOURS,
    MAX_DURATION_HOURS,
    MAX_PROPOSALS,
    Instant,
)
from kitward.maintenance_scheduling_support import checked_buffer as _checked_buffer
from kitward.maintenance_scheduling_support import checked_exclusion as _checked_exclusion
from kitward.maintenance_scheduling_support import checked_instant as _checked_instant
from kitward.maintenance_scheduling_support import checked_workday as _checked_workday
from kitward.maintenance_scheduling_support import earliest_fit as _earliest_fit
from kitward.maintenance_scheduling_support import free_gaps as _free_gaps
from kitward.maintenance_scheduling_support import hold_dict as _hold_dict
from kitward.maintenance_scheduling_support import holds as _holds
from kitward.maintenance_scheduling_support import seconds as _seconds
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import require_int

__all__ = [
    "MAX_BUFFER_HOURS",
    "MAX_DURATION_HOURS",
    "MAX_PROPOSALS",
    "Instant",
    "check_maintenance_window",
    "proposal_rows",
    "propose_maintenance_windows",
]


def check_maintenance_window(
    store: Store,
    asset_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    buffer_hours: int = 0,
    exclude_order_id: int | None = None,
) -> dict[str, Any]:
    """Every conflict for one candidate window, exactly.

    ``conflicts`` overlap the window itself, each with its overlap in
    seconds; ``buffer_violations`` do not overlap but come within
    ``buffer_hours`` of it, each with the clear gap in seconds. The
    window is ``free`` only when both lists are empty and the asset is
    serviceable -- the same answer ``schedule_maintenance`` would give,
    with the reasons spelled out instead of the first clash only.
    """
    start = _checked_instant(starts_at, field="starts_at")
    end = _checked_instant(ends_at, field="ends_at")
    require_window(start, end, field="maintenance window")
    buffer = _checked_buffer(buffer_hours)
    asset = asset_by_code(store, asset_code)
    excluded = _checked_exclusion(store, asset, exclude_order_id)
    holds = _holds(store, int(asset["id"]), start - buffer, end + buffer, exclude_order_id=excluded)
    conflicts: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    for hold in holds:
        overlap = min(end, hold["ends_at"]) - max(start, hold["starts_at"])
        if overlap > timedelta(0):
            conflicts.append({**_hold_dict(hold), "overlap_seconds": _seconds(overlap)})
        elif buffer:
            gap = start - hold["ends_at"] if hold["ends_at"] <= start else hold["starts_at"] - end
            violations.append({**_hold_dict(hold), "gap_seconds": _seconds(gap)})
    serviceable = asset["status"] not in ("retired", "lost")
    return {
        "asset_code": asset["code"],
        "asset_status": asset["status"],
        "serviceable": serviceable,
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "duration_seconds": _seconds(end - start),
        "buffer_hours": _seconds(buffer) // 3600,
        "free": serviceable and not conflicts and not violations,
        "conflict_count": len(conflicts),
        "conflicts": conflicts,
        "buffer_violation_count": len(violations),
        "buffer_violations": violations,
    }


def propose_maintenance_windows(
    store: Store,
    asset_code: str,
    *,
    duration_hours: int,
    earliest: Instant,
    latest: Instant,
    count: int = 3,
    buffer_hours: int = 0,
    workday_start_hour: int | None = None,
    workday_end_hour: int | None = None,
    exclude_order_id: int | None = None,
) -> dict[str, Any]:
    """Earliest feasible maintenance windows inside a horizon, read-only.

    Each proposal names the free gap it sits in, the slack left in that
    gap after the work, and the nearest holds before and after it, so a
    planner can see what the window is squeezed between. Proposals are
    alternatives and never overlap each other.
    """
    duration_hours = require_int(
        duration_hours, field="duration_hours", minimum=1, maximum=MAX_DURATION_HOURS
    )
    count = require_int(count, field="count", minimum=1, maximum=MAX_PROPOSALS)
    buffer = _checked_buffer(buffer_hours)
    workday = _checked_workday(workday_start_hour, workday_end_hour)
    horizon_start = _checked_instant(earliest, field="earliest")
    horizon_end = _checked_instant(latest, field="latest")
    require_window(horizon_start, horizon_end, field="search horizon")
    asset = asset_by_code(store, asset_code)
    require_serviceable(asset, "be scheduled for maintenance")
    excluded = _checked_exclusion(store, asset, exclude_order_id)
    duration = timedelta(hours=duration_hours)
    holds = _holds(
        store,
        int(asset["id"]),
        horizon_start - buffer,
        horizon_end + buffer,
        exclude_order_id=excluded,
    )
    gaps = _free_gaps(holds, horizon_start, horizon_end, buffer)
    proposals: list[dict[str, Any]] = []
    cursor = horizon_start
    while len(proposals) < count:
        start = _earliest_fit(holds, cursor, duration, buffer, horizon_end, workday)
        if start is None:
            break
        end = start + duration
        gap = next(
            (bounds for bounds in gaps if bounds[0] <= start and end <= bounds[1]),
            (start, end),
        )
        before = [hold for hold in holds if hold["ends_at"] <= start]
        after = [hold for hold in holds if hold["starts_at"] >= end]
        proposals.append(
            {
                "starts_at": format_instant(start),
                "ends_at": format_instant(end),
                "duration_seconds": _seconds(duration),
                "gap_starts_at": format_instant(gap[0]),
                "gap_ends_at": format_instant(gap[1]),
                "gap_seconds": _seconds(gap[1] - gap[0]),
                "slack_seconds": _seconds(gap[1] - gap[0] - duration),
                "previous_hold": _hold_dict(before[-1]) if before else None,
                "next_hold": _hold_dict(after[0]) if after else None,
            }
        )
        cursor = end + buffer
    return {
        "asset_code": asset["code"],
        "asset_status": asset["status"],
        "duration_hours": duration_hours,
        "buffer_hours": _seconds(buffer) // 3600,
        "workday_start_hour": workday[0] if workday else None,
        "workday_end_hour": workday[1] if workday else None,
        "earliest": format_instant(horizon_start),
        "latest": format_instant(horizon_end),
        "requested_count": count,
        "proposal_count": len(proposals),
        "proposals": proposals,
        "hold_count": len(holds),
        "free_gap_count": len(gaps),
        "largest_free_gap_seconds": max((_seconds(b - a) for a, b in gaps), default=0),
    }


def proposal_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten proposals to one row each for CSV/table output."""
    proposals = report.get("proposals")
    if not isinstance(proposals, list) or not all(isinstance(row, Mapping) for row in proposals):
        raise ValidationError("report is not a maintenance proposal report", code="bad_report")
    return [
        {
            "asset_code": report.get("asset_code"),
            "starts_at": row["starts_at"],
            "ends_at": row["ends_at"],
            "duration_seconds": row["duration_seconds"],
            "gap_seconds": row["gap_seconds"],
            "slack_seconds": row["slack_seconds"],
        }
        for row in proposals
    ]
