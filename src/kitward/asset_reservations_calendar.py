"""Per-asset month calendar: one grid cell for every day of a month.

Where :mod:`kitward.calendar_report` answers with merged busy blocks and
free gaps over an arbitrary window, this module shapes the same holds
into the wall-calendar view a depot actually pins up: every UTC day of
one month, classified ``booked``, ``maintenance``, ``transfer`` or
``free``, with the exact holds behind each day and a printable grid.

The holds are exactly the blocking ones from
:mod:`kitward.calendar_report` — ``confirmed``/``fulfilled``
reservations, ``scheduled``/``in_progress`` maintenance and
``planned``/``in_transit`` transfers, half-open — so a day this grid
calls free is a day the booking rules would accept, and the busy
seconds here reconcile with ``asset_calendar`` over the same month.
Drafts, cancellations and finished work hold nothing and never appear.

A day can carry several kinds at once (a booking ending at 09:00 and a
service starting at 09:00, say). ``kinds`` lists every kind present;
``state`` is the single headline kind by the priority maintenance,
then transfer, then booked — the reason the asset is least available
wins the cell — and the day counts (``booked_days`` and friends) count
headline states, so they always sum to the days in the month.
``kind_day_counts`` counts each kind on every day it touches, so those
can sum higher. Busy seconds come from the merged blocks, never from
summing holds, so overlapping holds are not double counted; a day is
``fully_busy`` only when merged busy time covers all 86,400 seconds.

The grid is Monday-first UTC. In the text rendering a cell is the day
number plus a marker: ``B`` booked, ``M`` maintenance, ``T`` transfer,
``.`` free, with a lowercase letter when the hold covers only part of
the day. Retired and lost assets still get a calendar of their recorded
holds, with ``status`` in the result for the reader to judge. December
9999 is refused: its month end is not a representable instant, and a
calendar that silently dropped the last second would lie about it.
"""

from __future__ import annotations

import calendar as _calendar
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward.calendar_report import asset_calendar
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as _percent
from kitward.validation import require_int

UTC = timezone.utc

_DAY_SECONDS = 86_400
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
# Source kind in calendar_report -> headline state here.
_STATE_BY_KIND = {
    "reservation": "booked",
    "maintenance": "maintenance",
    "transfer": "transfer",
}
# Headline priority when a day carries several kinds: least available wins.
_PRIORITY = ("maintenance", "transfer", "booked")
_MARKERS = {"booked": "B", "maintenance": "M", "transfer": "T", "free": "."}


def _month_window(year: int, month: int) -> tuple[datetime, datetime, int]:
    checked_year = require_int(year, field="year", minimum=1970, maximum=9999)
    checked_month = require_int(month, field="month", minimum=1, maximum=12)
    if checked_year == 9999 and checked_month == 12:
        raise ValidationError("December 9999 has no representable month end", code="bad_month")
    start = datetime(checked_year, checked_month, 1, tzinfo=UTC)
    if checked_month == 12:
        end = datetime(checked_year + 1, 1, 1, tzinfo=UTC)
    else:
        end = datetime(checked_year, checked_month + 1, 1, tzinfo=UTC)
    return start, end, _calendar.monthrange(checked_year, checked_month)[1]


def _overlap_seconds(start: datetime, end: datetime, day_start: datetime, day_end: datetime) -> int:
    overlap_start = max(start, day_start)
    overlap_end = min(end, day_end)
    if overlap_end <= overlap_start:
        return 0
    return int((overlap_end - overlap_start).total_seconds())


def _day_holds(
    busy: list[dict[str, Any]], day_start: datetime, day_end: datetime
) -> list[dict[str, Any]]:
    """The holds touching one day, clipped to it, in start order."""
    holds: list[dict[str, Any]] = []
    for block in busy:
        for source in block["sources"]:
            start = parse_instant(str(source["starts_at"]))
            end = parse_instant(str(source["ends_at"]))
            seconds = _overlap_seconds(start, end, day_start, day_end)
            if not seconds:
                continue
            holds.append(
                {
                    "kind": _STATE_BY_KIND[str(source["kind"])],
                    "id": int(source["id"]),
                    "status": source["status"],
                    "starts_at": format_instant(max(start, day_start)),
                    "ends_at": format_instant(min(end, day_end)),
                    "seconds": seconds,
                }
            )
    holds.sort(key=lambda hold: (hold["starts_at"], hold["ends_at"], hold["kind"], hold["id"]))
    return holds


def _longest_free_streak(days: list[dict[str, Any]]) -> dict[str, Any]:
    best_start: str | None = None
    best_end: str | None = None
    best = 0
    run_start: str | None = None
    run = 0
    for day in days:
        if day["state"] == "free":
            if run == 0:
                run_start = str(day["date"])
            run += 1
            if run > best:
                best, best_start, best_end = run, run_start, str(day["date"])
        else:
            run = 0
            run_start = None
    return {"days": best, "starts_on": best_start, "ends_on": best_end}


def asset_month_calendar(store: Store, asset_code: str, year: int, month: int) -> dict[str, Any]:
    """One asset's calendar grid for one UTC month. Read-only.

    ``days`` has one row per day of the month in date order; ``weeks``
    is the same days as a Monday-first grid of day numbers, ``None``
    padding the partial first and last weeks. Headline day counts sum
    to ``days_in_month``; busy and free seconds sum to the month's
    seconds and match ``asset_calendar`` over the month exactly.
    """
    start, end, days_in_month = _month_window(year, month)
    base = asset_calendar(store, asset_code, start, end)
    busy: list[dict[str, Any]] = base["busy"]

    days: list[dict[str, Any]] = []
    for offset in range(days_in_month):
        day_start = start + timedelta(days=offset)
        day_end = day_start + timedelta(days=1)
        holds = _day_holds(busy, day_start, day_end)
        kinds = [kind for kind in _PRIORITY if any(h["kind"] == kind for h in holds)]
        busy_seconds = sum(
            _overlap_seconds(
                parse_instant(str(block["starts_at"])),
                parse_instant(str(block["ends_at"])),
                day_start,
                day_end,
            )
            for block in busy
        )
        days.append(
            {
                "date": day_start.date().isoformat(),
                "day": day_start.day,
                "weekday": _WEEKDAYS[day_start.weekday()],
                "state": kinds[0] if kinds else "free",
                "kinds": kinds,
                "holds": holds,
                "busy_seconds": busy_seconds,
                "free_seconds": _DAY_SECONDS - busy_seconds,
                "fully_busy": busy_seconds == _DAY_SECONDS,
                "partial": 0 < busy_seconds < _DAY_SECONDS,
            }
        )

    weeks: list[list[int | None]] = []
    week: list[int | None] = [None] * start.weekday()
    for day in days:
        week.append(int(day["day"]))
        if len(week) == 7:
            weeks.append(week)
            week = []
    if week:
        weeks.append(week + [None] * (7 - len(week)))

    state_counts = {
        state: sum(1 for day in days if day["state"] == state)
        for state in ("booked", "maintenance", "transfer", "free")
    }
    month_seconds = days_in_month * _DAY_SECONDS
    busy_seconds = int(base["busy_seconds"])
    return {
        "asset_code": base["asset_code"],
        "name": base["name"],
        "depot_code": base["depot_code"],
        "status": base["status"],
        "year": start.year,
        "month": start.month,
        "month_name": _calendar.month_name[start.month],
        "starts_at": base["starts_at"],
        "ends_at": base["ends_at"],
        "days_in_month": days_in_month,
        "days": days,
        "weeks": weeks,
        "booked_days": state_counts["booked"],
        "maintenance_days": state_counts["maintenance"],
        "transfer_days": state_counts["transfer"],
        "free_days": state_counts["free"],
        "busy_days": days_in_month - state_counts["free"],
        "kind_day_counts": {
            kind: sum(1 for day in days if kind in day["kinds"]) for kind in _PRIORITY
        },
        "fully_busy_days": sum(1 for day in days if day["fully_busy"]),
        "partial_days": sum(1 for day in days if day["partial"]),
        "busy_seconds": busy_seconds,
        "free_seconds": month_seconds - busy_seconds,
        "busy_percent": _percent(busy_seconds, month_seconds),
        "longest_free_streak": _longest_free_streak(days),
    }


def _checked_calendar(calendar: Mapping[str, Any]) -> Mapping[str, Any]:
    """Refuse a foreign mapping rather than rendering a guess."""
    if not isinstance(calendar, Mapping):
        raise ValidationError("expected a month calendar mapping", code="bad_calendar")
    days = calendar.get("days")
    weeks = calendar.get("weeks")
    if (
        not isinstance(calendar.get("asset_code"), str)
        or not isinstance(calendar.get("month_name"), str)
        or not isinstance(calendar.get("year"), int)
        or not isinstance(days, list)
        or not days
        or not isinstance(weeks, list)
        or any(
            not isinstance(day, Mapping)
            or day.get("state") not in _MARKERS
            or not isinstance(day.get("day"), int)
            or not isinstance(day.get("fully_busy"), bool)
            for day in days
        )
    ):
        raise ValidationError("expected a month calendar mapping", code="bad_calendar")
    return calendar


def render_month_calendar(calendar: Mapping[str, Any]) -> str:
    """Render a month calendar as a fixed-width Monday-first grid.

    Deterministic: the same calendar renders byte-for-byte the same
    text. Each cell is the day number and its state marker, lowercase
    when the day is only partly held.
    """
    checked = _checked_calendar(calendar)
    days = {int(day["day"]): day for day in checked["days"]}
    lines = [
        f"{checked['asset_code']} ({checked.get('name') or checked['asset_code']})"
        f" - {checked['month_name']} {checked['year']}",
        f"Depot: {checked.get('depot_code') or 'unknown'}"
        f"  Status: {checked.get('status') or 'unknown'}",
        " ".join(f"{name:>3}" for name in _WEEKDAYS),
    ]
    for week in checked["weeks"]:
        cells: list[str] = []
        for number in week:
            if number is None:
                cells.append("   ")
                continue
            day = days[int(number)]
            marker = _MARKERS[str(day["state"])]
            if marker != "." and not day["fully_busy"]:
                marker = marker.lower()
            cells.append(f"{int(number):2d}{marker}")
        lines.append(" ".join(cells).rstrip())
    lines.append("Legend: B booked, M maintenance, T transfer, . free; lowercase = part day")
    lines.append(
        f"Booked {checked['booked_days']}, maintenance {checked['maintenance_days']},"
        f" transfer {checked['transfer_days']}, free {checked['free_days']}"
        f" of {checked['days_in_month']} days"
    )
    return "\n".join(lines) + "\n"
