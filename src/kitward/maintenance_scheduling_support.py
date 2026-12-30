"""Support layer for the maintenance scheduling assistant.

Boundary checks for instants, buffers, workdays and the rescheduling
exclusion, the one-query load of every live hold on an asset, and the
pure interval search (earliest fit, free gaps, workday jumps) the
proposal report is assembled from. Nothing here writes.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward.blocks import BLOCKING_BOOKINGS, BLOCKING_MAINTENANCE, BLOCKING_TRANSFERS
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

UTC = timezone.utc
Instant = datetime | str

MAX_DURATION_HOURS = 24 * 31
MAX_BUFFER_HOURS = 24 * 7
MAX_PROPOSALS = 20
_SIGNED_64_MAX = 2**63 - 1
_FRACTIONAL = re.compile(r"\.\d")


def checked_instant(value: Instant, *, field: str) -> datetime:
    if isinstance(value, str):
        if _FRACTIONAL.search(value):
            raise ValidationError(f"{field} must be a whole second", code="bad_time")
        return parse_instant(value, field=field)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(f"{field} must be a timezone-aware datetime", code="bad_time")
    if value.microsecond:
        # Stored instants have second precision; never truncate silently.
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    return value.astimezone(UTC)


def checked_buffer(buffer_hours: int) -> timedelta:
    buffer_hours = require_int(
        buffer_hours, field="buffer_hours", minimum=0, maximum=MAX_BUFFER_HOURS
    )
    return timedelta(hours=buffer_hours)


def checked_workday(
    workday_start_hour: int | None, workday_end_hour: int | None
) -> tuple[int, int] | None:
    if (workday_start_hour is None) != (workday_end_hour is None):
        raise ValidationError(
            "workday_start_hour and workday_end_hour must be given together",
            code="bad_workday",
        )
    if workday_start_hour is None or workday_end_hour is None:
        return None
    start = require_int(workday_start_hour, field="workday_start_hour", minimum=0, maximum=23)
    end = require_int(workday_end_hour, field="workday_end_hour", minimum=1, maximum=24)
    if end <= start:
        raise ValidationError(
            "workday_end_hour must be after workday_start_hour", code="bad_workday"
        )
    return start, end


def checked_exclusion(
    store: Store, asset: dict[str, Any], exclude_order_id: int | None
) -> int | None:
    if exclude_order_id is None:
        return None
    order_id = require_int(
        exclude_order_id, field="exclude_order_id", minimum=1, maximum=_SIGNED_64_MAX
    )
    row = store.fetch_one("SELECT asset_id FROM maintenance_orders WHERE id = ?", (order_id,))
    if row is None:
        raise NotFoundError(
            f"no maintenance order with id {order_id}", code="maintenance_not_found"
        )
    if int(row["asset_id"]) != int(asset["id"]):
        raise ValidationError(
            f"maintenance order {order_id} belongs to another asset",
            code="exclude_mismatch",
        )
    return order_id


def holds(
    store: Store,
    asset_id: int,
    start: datetime,
    end: datetime,
    *,
    exclude_order_id: int | None,
) -> list[dict[str, Any]]:
    """Every live hold overlapping ``[start, end)``, unclipped, one query."""
    start_text, end_text = format_instant(start), format_instant(end)
    rows = store.fetch_all(
        """
        SELECT kind, source_id, status, starts_at, ends_at FROM (
            SELECT 'reservation' AS kind, r.id AS source_id, r.status AS status,
                   r.starts_at AS starts_at, r.ends_at AS ends_at
            FROM reservations r
            JOIN reservation_lines rl ON rl.reservation_id = r.id
            WHERE rl.asset_id = ? AND r.status IN (?, ?)
              AND r.starts_at < ? AND r.ends_at > ?
            UNION ALL
            SELECT 'maintenance', mo.id, mo.status, mo.starts_at, mo.ends_at
            FROM maintenance_orders mo
            WHERE mo.asset_id = ? AND mo.status IN (?, ?)
              AND mo.starts_at < ? AND mo.ends_at > ?
              AND (? IS NULL OR mo.id != ?)
            UNION ALL
            SELECT 'transfer', t.id, t.status, t.starts_at, t.ends_at
            FROM transfers t
            WHERE t.asset_id = ? AND t.status IN (?, ?)
              AND t.starts_at < ? AND t.ends_at > ?
        )
        ORDER BY starts_at, ends_at, kind, source_id
        """,
        (
            asset_id,
            *BLOCKING_BOOKINGS,
            end_text,
            start_text,
            asset_id,
            *BLOCKING_MAINTENANCE,
            end_text,
            start_text,
            exclude_order_id,
            exclude_order_id,
            asset_id,
            *BLOCKING_TRANSFERS,
            end_text,
            start_text,
        ),
    )
    found = []
    for row in rows:
        found.append(
            {
                "kind": str(row["kind"]),
                "source_id": int(row["source_id"]),
                "status": str(row["status"]),
                "starts_at": parse_instant(str(row["starts_at"])),
                "ends_at": parse_instant(str(row["ends_at"])),
            }
        )
    return found


def hold_dict(hold: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": hold["kind"],
        "source_id": hold["source_id"],
        "status": hold["status"],
        "starts_at": format_instant(hold["starts_at"]),
        "ends_at": format_instant(hold["ends_at"]),
    }


def seconds(delta: timedelta) -> int:
    return int(delta.total_seconds())


def workday_jump(
    candidate: datetime, duration: timedelta, workday: tuple[int, int]
) -> datetime | None:
    """The next start at or after ``candidate`` inside the workday, if any.

    ``None`` means ``candidate`` itself already fits the workday.
    """
    start_hour, end_hour = workday
    day_start = candidate.replace(hour=start_hour, minute=0, second=0)
    day_end = candidate.replace(hour=0, minute=0, second=0) + timedelta(hours=end_hour)
    if candidate < day_start:
        return day_start
    if candidate + duration > day_end:
        return day_start + timedelta(days=1)
    return None


def earliest_fit(
    hold_list: list[dict[str, Any]],
    cursor: datetime,
    duration: timedelta,
    buffer: timedelta,
    latest: datetime,
    workday: tuple[int, int] | None,
) -> datetime | None:
    """Earliest start at or after ``cursor`` whose window clears every hold."""
    candidate = cursor
    while candidate + duration <= latest:
        jump: datetime | None = None
        for hold in hold_list:
            if hold["starts_at"] - buffer < candidate + duration and (
                candidate < hold["ends_at"] + buffer
            ):
                jump = hold["ends_at"] + buffer
                break
        if jump is None and workday is not None:
            jump = workday_jump(candidate, duration, workday)
        if jump is None:
            return candidate
        candidate = jump
    return None


def free_gaps(
    hold_list: list[dict[str, Any]],
    earliest: datetime,
    latest: datetime,
    buffer: timedelta,
) -> list[tuple[datetime, datetime]]:
    """Free intervals inside the horizon, holds expanded by the buffer."""
    gaps: list[tuple[datetime, datetime]] = []
    cursor = earliest
    for hold in hold_list:
        blocked_start = max(hold["starts_at"] - buffer, earliest)
        blocked_end = min(hold["ends_at"] + buffer, latest)
        if blocked_start > cursor:
            gaps.append((cursor, blocked_start))
        cursor = max(cursor, blocked_end)
    if cursor < latest:
        gaps.append((cursor, latest))
    return gaps
