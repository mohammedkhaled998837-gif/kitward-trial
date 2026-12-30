"""Block loading and entry shaping for fleet availability.

The report module owns validation, filtering and assembly; this
helper owns the horizon blocks themselves: loading every block that
overlaps the horizon, merging them per asset, shaping one asset's
entry, and the summary/daily rollups over those entries.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.asset_report_support import checked_int as checked_int
from kitward.asset_report_support import require_registered as require_registered
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as _percent
from kitward.trend_support import rounded as _rounded

Instant = datetime | str

DAY_SECONDS = 86_400
MAX_LIMIT = 1000
MAX_HORIZON_DAYS = 90
RENTABLE = ("available", "maintenance")
# Covering-block kinds in priority order at as_of, highest first.
STATE_OF_KIND = {
    "rental": "out_on_hire",
    "maintenance": "in_maintenance",
    "transfer": "in_transit",
    "transfer_planned": "transfer_planned",
    "reservation": "reserved",
}
PRIORITY = {kind: rank for rank, kind in enumerate(STATE_OF_KIND)}
STATES = ("available", *STATE_OF_KIND.values())
ROW_DROP = {"name", "next_block_at", "blocked_seconds", "available_seconds", "reasons"}

# One block: (starts_at, horizon end, kind, expected end or None).
Block = tuple[datetime, datetime, str, datetime | None]


def evaluation_instant(as_of: Instant | None) -> datetime:
    # parse_instant truncates fractional seconds in text; refuse them
    # first so truncation can never move an asset across a boundary.
    # The shared helper refuses offset-less, broken and wide tzinfo
    # typed; never probe utcoffset() here, it can raise raw.
    if isinstance(as_of, str) and ("." in as_of or "," in as_of):
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    return markers.stored_moment(as_of, field="as_of")


def horizon_end(moment: datetime, horizon: int) -> datetime:
    try:
        return moment + timedelta(days=horizon)
    except OverflowError as exc:
        raise ValidationError(
            "as_of plus horizon_days is beyond the last representable instant",
            code="bad_time",
        ) from exc


def _days(seconds: int) -> float:
    return _rounded(Fraction(seconds, DAY_SECONDS))


def blocks(store: Store, as_of: datetime, horizon_end: datetime) -> dict[int, list[Block]]:
    """Every block overlapping the horizon, keyed by asset id."""
    loaded: dict[int, list[Block]] = {}

    def add(asset_id: int, start: datetime, end: datetime, kind: str, expected: datetime) -> None:
        if start < horizon_end and end > as_of:
            loaded.setdefault(asset_id, []).append((start, end, kind, expected))

    for row in store.fetch_all(
        "SELECT rl.asset_id, r.checked_out_at, r.due_at, r.returned_at "
        "FROM rentals r JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id"
    ):
        start = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        due = parse_instant(str(row["due_at"]), field="due_at")
        if row["returned_at"] is None:
            # Still out: no known return, so the horizon stays blocked
            # and the due instant is only the expectation beside it.
            add(int(row["asset_id"]), start, horizon_end, "rental", due)
        else:
            returned = parse_instant(str(row["returned_at"]), field="returned_at")
            add(int(row["asset_id"]), start, returned, "rental", returned)
    # Windowed blocks; work/transit already under way past its planned
    # end still blocks, so its horizon end extends to the horizon.
    specs = (
        (
            "SELECT rl.asset_id, r.starts_at, r.ends_at, r.status FROM reservations r "
            "JOIN reservation_lines rl ON rl.reservation_id = r.id WHERE r.status = 'confirmed'",
            {"confirmed": ("reservation", False)},
        ),
        (
            "SELECT asset_id, starts_at, ends_at, status FROM maintenance_orders "
            "WHERE status IN ('scheduled', 'in_progress')",
            {"scheduled": ("maintenance", False), "in_progress": ("maintenance", True)},
        ),
        (
            "SELECT asset_id, starts_at, ends_at, status FROM transfers "
            "WHERE status IN ('planned', 'in_transit')",
            {"planned": ("transfer_planned", False), "in_transit": ("transfer", True)},
        ),
    )
    for query, kinds in specs:
        for row in store.fetch_all(query):
            start = parse_instant(str(row["starts_at"]), field="starts_at")
            end = parse_instant(str(row["ends_at"]), field="ends_at")
            kind, underway = kinds[str(row["status"])]
            horizon = horizon_end if underway and end <= as_of else end
            add(int(row["asset_id"]), start, horizon, kind, end)
    return loaded


def _merged(
    asset_blocks: list[Block], as_of: datetime, horizon_end: datetime
) -> list[tuple[datetime, datetime]]:
    """Blocks clipped to the horizon and merged, touching included."""
    clipped = sorted(
        (max(start, as_of), min(end, horizon_end))
        for start, end, _kind, _expected in asset_blocks
        if max(start, as_of) < min(end, horizon_end)
    )
    merged: list[tuple[datetime, datetime]] = []
    for start, end in clipped:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def entry(
    row: dict[str, Any], asset_blocks: list[Block], as_of: datetime, horizon_end: datetime
) -> dict[str, Any]:
    horizon_seconds = int((horizon_end - as_of).total_seconds())
    base = {
        "asset_code": row["code"],
        "name": row["name"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "daily_rate_cents": int(row["daily_rate_cents"]),
        "replacement_cents": int(row["replacement_cents"]),
    }
    retired = row["status"] not in RENTABLE
    if retired:
        asset_blocks = [(as_of, horizon_end, "maintenance", None)]
    covering = [block for block in asset_blocks if block[0] <= as_of < block[1]]
    covering.sort(key=lambda block: PRIORITY[block[2]])
    unknown_maintenance = row["status"] == "maintenance" and not any(
        block[2] == "maintenance" for block in covering
    )
    if unknown_maintenance:
        # In the workshop with no open order: no return date exists,
        # so the whole horizon is blocked and the end stays unknown.
        asset_blocks = [*asset_blocks, (as_of, horizon_end, "maintenance", None)]
        covering = [block for block in asset_blocks if block[0] <= as_of < block[1]]
        covering.sort(key=lambda block: PRIORITY[block[2]])
    merged = _merged(asset_blocks, as_of, horizon_end)
    blocked_seconds = sum(int((end - start).total_seconds()) for start, end in merged)
    available_seconds = horizon_seconds - blocked_seconds
    if covering:
        _start, _end, kind, expected = covering[0]
        state = STATE_OF_KIND[kind]
        blocked_until = None if expected is None else format_instant(expected)
        overdue = expected is not None and expected <= as_of
    else:
        state, blocked_until, overdue = "available", None, False
    covering_merged = next(((start, end) for start, end in merged if start <= as_of < end), None)
    if state == "available":
        available_from: str | None = format_instant(as_of)
    elif covering_merged is not None and covering_merged[1] < horizon_end:
        available_from = format_instant(covering_merged[1])
    else:
        available_from = None
    future = [start for start, _end in merged if start > as_of]
    next_block_at = format_instant(min(future)) if future else None
    free_until = next_block_at if state == "available" else None
    # Longest free stretch inside the horizon, edges included.
    stretches = []
    cursor = as_of
    for start, end in merged:
        stretches.append(int((start - cursor).total_seconds()))
        cursor = max(cursor, end)
    stretches.append(int((horizon_end - cursor).total_seconds()))
    reasons = [state]
    if overdue:
        reasons.append("overdue")
    if unknown_maintenance and not retired:
        reasons.append("no_open_order")
    if blocked_seconds == 0:
        reasons.append("no_blocks")
    if available_seconds == 0 and not retired:
        reasons.append("fully_blocked")
    if retired:
        state, reasons = str(row["status"]), [str(row["status"])]
        blocked_until = available_from = free_until = next_block_at = None
        overdue = False
    return {
        **base,
        "state": state,
        "available_now": state == "available",
        "blocked_until": blocked_until,
        "overdue": overdue,
        "available_from": available_from,
        "free_until": free_until,
        "next_block_at": next_block_at,
        "blocked_seconds": blocked_seconds,
        "available_seconds": available_seconds,
        "available_days": _days(available_seconds),
        "availability_percent": _percent(available_seconds, horizon_seconds),
        "longest_free_days": _days(max(stretches)),
        "reasons": reasons,
        "_merged": merged,
    }


def summary(entries: list[dict[str, Any]], horizon_seconds: int) -> dict[str, Any]:
    available_seconds = sum(int(item["available_seconds"]) for item in entries)
    capacity_seconds = horizon_seconds * len(entries)
    now_count = sum(1 for item in entries if item["available_now"])
    return {
        "asset_count": len(entries),
        "state_counts": {s: sum(1 for e in entries if e["state"] == s) for s in STATES},
        "available_now_count": now_count,
        "available_now_percent": _percent(now_count, len(entries)),
        "overdue_count": sum(1 for item in entries if item["overdue"]),
        "available_asset_days": _days(available_seconds),
        "capacity_asset_days": _days(capacity_seconds),
        "availability_percent": _percent(available_seconds, capacity_seconds),
        "replacement_cents": sum(int(item["replacement_cents"]) for item in entries),
        "available_replacement_cents": sum(
            int(item["replacement_cents"]) for item in entries if item["available_now"]
        ),
    }


def daily(
    entries: list[dict[str, Any]], as_of: datetime, horizon_end: datetime
) -> list[dict[str, Any]]:
    days = []
    day_start = datetime.combine(as_of.date(), time.min, tzinfo=timezone.utc)
    while day_start < horizon_end:
        start = max(day_start, as_of)
        try:
            next_day = day_start + timedelta(days=1)
        except OverflowError:  # horizon ends on the last representable day
            next_day = horizon_end
        end = min(next_day, horizon_end)
        span = int((end - start).total_seconds())
        available = 0
        fully = partial = unavailable = 0
        for item in entries:
            blocked = sum(
                int((min(block_end, end) - max(block_start, start)).total_seconds())
                for block_start, block_end in item["_merged"]
                if max(block_start, start) < min(block_end, end)
            )
            available += span - blocked
            if blocked == 0:
                fully += 1
            elif blocked >= span:
                unavailable += 1
            else:
                partial += 1
        days.append(
            {
                "date": day_start.date().isoformat(),
                "starts_at": format_instant(start),
                "ends_at": format_instant(end),
                "fleet_count": len(entries),
                "capacity_asset_days": _days(span * len(entries)),
                "available_asset_days": _days(available),
                "availability_percent": _percent(available, span * len(entries)),
                "fully_available_count": fully,
                "partially_available_count": partial,
                "unavailable_count": unavailable,
            }
        )
        day_start = next_day
    return days
