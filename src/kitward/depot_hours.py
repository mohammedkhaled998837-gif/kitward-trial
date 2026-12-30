"""Depot opening hours from a caller-held weekly schedule.

The schedule lives with the caller, not in the database, like the
seasonal pricing calendar. Each call takes a mapping of depot code to
``{"weekly": {weekday: [[opens, closes], ...]}, "exceptions":
{date: [...]}}``, for example Monday to Friday 08:00-17:00, Saturday
09:00-13:00, Sunday closed, and ``"2026-12-25": []`` for a holiday.

Times are UTC wall-clock ``HH:MM`` and intervals are half-open
``[opens, closes)``: open at the opening instant, closed at the
closing instant. A close of ``24:00`` is midnight ending that day.
Split shifts are several intervals in one day; they must not overlap
(the reported closing time would depend on list order), touching
intervals merge into one continuous opening, and overnight intervals
are refused — a night depot states the after-midnight part on the
next day. An exception replaces that date's weekly hours entirely;
weekdays missing from ``weekly`` are closed, and ``exceptions`` may
be omitted. A depot missing from the mapping has no configured
hours: :func:`check_open` refuses to guess for it, while fleet-wide
answers report it as unconfigured.

Nothing here writes. :func:`delivery_warnings` reads the day's
scheduled and en-route jobs and flags those outside the attributed
depot's hours (home depot of the rental's first asset, as on the
route sheet); scheduling is unchanged, because an out-of-hours
delivery may be deliberate.

Limits, plainly: the schedule is whatever the caller passes each
call, so nothing records which schedule judged a past check; and
hours are UTC with no depot-local timezone or daylight saving, so a
depot far from UTC states its local hours shifted into UTC.
"""

from __future__ import annotations

from datetime import date as calendar_date
from datetime import datetime, time, timedelta
from typing import Any

from kitward.depot_hours_schedule import WEEKDAYS, _day, _instant, _schedule
from kitward.depot_hours_status import SEARCH_DAYS as _SEARCH_DAYS
from kitward.depot_hours_status import configured as _configured
from kitward.depot_hours_status import known as _known
from kitward.depot_hours_status import status as _status
from kitward.errors import NotFoundError
from kitward.store import UTC, Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code, require_int

_ACTIVE = ("scheduled", "en_route")


def validate_hours(hours: Any) -> dict[str, Any]:
    """Normalised schedule: every weekday present, intervals merged.

    Pure validation; codes are checked against the register by the
    store-taking functions, not here.
    """
    depots: dict[str, Any] = {}
    for code, entry in sorted(_schedule(hours).items()):
        depots[code] = {
            "weekly": {
                day: [i.pair() for i in entry.weekly[index]] for index, day in enumerate(WEEKDAYS)
            },
            "exceptions": {
                day.isoformat(): [i.pair() for i in entry.exceptions[day]]
                for day in sorted(entry.exceptions)
            },
            "weekly_open_minutes": sum(i.closes - i.opens for day in entry.weekly for i in day),
        }
    return {"depots": depots, "depot_count": len(depots)}


def check_open(
    store: Store, hours: Any, depot_code: str, at: datetime | str | None = None
) -> dict[str, Any]:
    """Whether one depot is open at an instant, and when that changes.

    Refuses a depot with no configured hours rather than guessing.
    An inactive depot is never open, whatever the schedule says.
    """
    schedule, depots = _known(store, hours)
    code, entry, depot = _configured(schedule, depots, depot_code)
    return _status(code, entry, depot, _instant(at))


def next_opening(
    store: Store, hours: Any, depot_code: str, at: datetime | str | None = None
) -> dict[str, Any]:
    """When the depot next opens after an instant.

    ``next_opening_at`` is ``None`` while open (``closes_at`` says
    until when) and when no opening exists within the named horizon.
    """
    status = check_open(store, hours, depot_code, at)
    keys = (
        "depot_code",
        "at",
        "open",
        "reason",
        "closes_at",
        "next_opening_at",
        "seconds_until_opening",
    )
    return {**{key: status[key] for key in keys}, "search_horizon_days": _SEARCH_DAYS}


def day_schedule(
    store: Store, hours: Any, depot_code: str, on_date: calendar_date | str
) -> dict[str, Any]:
    """One depot's intervals on one UTC date, exception included."""
    schedule, depots = _known(store, hours)
    code, entry, depot = _configured(schedule, depots, depot_code)
    day = _day(on_date)
    intervals, is_exception = entry.on(day)
    return {
        "depot_code": code,
        "depot_active": bool(depot["active"]),
        "date": day.isoformat(),
        "weekday": WEEKDAYS[day.weekday()],
        "exception_day": is_exception,
        "intervals": [
            {
                "opens": i.pair()[0],
                "closes": i.pair()[1],
                "opens_at": format_instant(i.instants(day)[0]),
                "closes_at": format_instant(i.instants(day)[1]),
                "minutes": i.closes - i.opens,
            }
            for i in intervals
        ],
        "open_minutes": sum(i.closes - i.opens for i in intervals),
    }


def all_depot_statuses(
    store: Store, hours: Any, at: datetime | str | None = None
) -> dict[str, Any]:
    """Every depot's status at an instant, unconfigured ones included."""
    schedule, depots = _known(store, hours)
    moment = _instant(at)
    rows = []
    for code in sorted(depots):
        entry = schedule.get(code)
        if entry is not None:
            rows.append(_status(code, entry, depots[code], moment))
        else:
            rows.append(
                {
                    "depot_code": code,
                    "depot_active": bool(depots[code]["active"]),
                    "at": format_instant(moment),
                    "open": False,
                    "reason": "hours_not_configured",
                    "exception_day": False,
                    "opens_at": None,
                    "closes_at": None,
                    "seconds_until_close": None,
                    "next_opening_at": None,
                    "seconds_until_opening": None,
                }
            )
    return {
        "at": format_instant(moment),
        "depots": rows,
        "open_count": sum(1 for row in rows if row["open"]),
        "closed_count": sum(1 for row in rows if not row["open"]),
        "unconfigured_count": sum(1 for row in rows if row["reason"] == "hours_not_configured"),
    }


def delivery_warnings(
    store: Store,
    hours: Any,
    on_date: calendar_date | str,
    *,
    depot_code: str | None = None,
    closing_lead_minutes: int = 60,
) -> dict[str, Any]:
    """Flag the day's live delivery jobs that clash with depot hours.

    A job warns when its attributed depot is inactive, unconfigured,
    closed at the scheduled instant, or closes within
    ``closing_lead_minutes`` after it (a job at the closing instant
    is already outside hours). Terminal jobs are counted under
    ``excluded_by_status`` and never warned about.
    """
    lead = require_int(
        closing_lead_minutes, field="closing_lead_minutes", minimum=0, maximum=24 * 60
    )
    schedule, depots = _known(store, hours)
    wanted = None
    if depot_code is not None:
        wanted = require_code(depot_code, field="depot_code")
        if wanted not in depots:
            raise NotFoundError(f"no depot with code {wanted!r}", code="depot_not_found")
    day = _day(on_date)
    start = datetime.combine(day, time.min, tzinfo=UTC)
    try:
        end = format_instant(start + timedelta(days=1))
    except OverflowError:  # 9999-12-31 has no next day
        end = f"{day.isoformat()}T23:59:60Z"
    jobs = store.fetch_all(
        "SELECT d.id AS delivery_id, d.rental_id, d.kind, d.status, d.scheduled_at, "
        "c.code AS customer_code, "
        "(SELECT dp.code FROM reservation_lines rl JOIN assets a ON a.id = rl.asset_id "
        "JOIN depots dp ON dp.id = a.depot_id "
        "JOIN rentals rt2 ON rt2.reservation_id = rl.reservation_id "
        "WHERE rt2.id = d.rental_id ORDER BY a.id LIMIT 1) AS depot_code "
        "FROM deliveries d JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE d.scheduled_at >= ? AND d.scheduled_at < ? ORDER BY d.scheduled_at, d.id",
        (format_instant(start), end),
    )
    warnings: list[dict[str, Any]] = []
    checked = 0
    excluded: dict[str, int] = {}
    for job in jobs:
        status = str(job["status"])
        if status not in _ACTIVE:
            excluded[status] = excluded.get(status, 0) + 1
            continue
        job_depot = str(job["depot_code"]) if job["depot_code"] is not None else None
        if wanted is not None and job_depot != wanted:
            continue
        checked += 1
        base = {
            "delivery_id": int(job["delivery_id"]),
            "rental_id": int(job["rental_id"]),
            "kind": str(job["kind"]),
            "status": status,
            "scheduled_at": str(job["scheduled_at"]),
            "customer_code": str(job["customer_code"]),
            "depot_code": job_depot,
        }
        entry = schedule.get(job_depot) if job_depot else None
        if entry is None or job_depot is None:
            reason = "no_depot" if job_depot is None else "hours_not_configured"
            warnings.append({**base, "reason": reason, "closes_at": None, "next_opening_at": None})
            continue
        moment = parse_instant(str(job["scheduled_at"]), field="scheduled_at")
        judged = _status(job_depot, entry, depots[job_depot], moment)
        if not judged["open"]:
            reason = "depot_inactive" if judged["reason"] == "depot_inactive" else "outside_hours"
            warnings.append(
                {
                    **base,
                    "reason": reason,
                    "closes_at": None,
                    "next_opening_at": judged["next_opening_at"],
                }
            )
        elif (
            lead
            and judged["seconds_until_close"] is not None
            and judged["seconds_until_close"] <= lead * 60
        ):
            warnings.append(
                {
                    **base,
                    "reason": "closes_soon",
                    "closes_at": judged["closes_at"],
                    "next_opening_at": None,
                }
            )
    return {
        "date": day.isoformat(),
        "depot_code": wanted,
        "closing_lead_minutes": lead,
        "checked_jobs": checked,
        "warning_count": len(warnings),
        "warnings": warnings,
        "excluded_by_status": dict(sorted(excluded.items())),
    }
