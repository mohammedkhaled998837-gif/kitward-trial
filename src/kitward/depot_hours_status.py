"""Judging one depot against its caller-held opening schedule.

Split from :mod:`kitward.depot_hours` at the status seam: this
module checks schedule codes against the depot register, resolves a
configured depot, searches for the next opening, and shapes the
open/closed status answer; the public report functions live there.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from kitward.depot_hours_schedule import _bad, _DepotHours, _schedule
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

SEARCH_DAYS = 371


def known(store: Store, hours: Any) -> tuple[dict[str, _DepotHours], dict[str, dict[str, Any]]]:
    """Parsed schedule plus register, refusing codes naming no real depot.

    A mistyped code would otherwise do nothing while the real depot
    reads as unconfigured.
    """
    schedule = _schedule(hours)
    depots = {
        str(row["code"]): row for row in store.fetch_all("SELECT * FROM depots ORDER BY code")
    }
    unknown = sorted(set(schedule) - set(depots))
    if unknown:
        raise NotFoundError(
            f"hours names unknown depots: {', '.join(unknown)}", code="depot_not_found"
        )
    return schedule, depots


def configured(
    schedule: Mapping[str, _DepotHours], depots: Mapping[str, Any], depot_code: str
) -> tuple[str, _DepotHours, dict[str, Any]]:
    code = require_code(depot_code, field="depot_code")
    if code not in depots:
        raise NotFoundError(f"no depot with code {code!r}", code="depot_not_found")
    entry = schedule.get(code)
    if entry is None:
        raise _bad(f"no opening hours are configured for depot {code!r}", "hours_not_configured")
    return code, entry, depots[code]


def next_opening_after(entry: _DepotHours, moment: datetime) -> datetime | None:
    """First opening strictly after ``moment``, within the horizon."""
    for offset in range(SEARCH_DAYS + 1):
        try:
            day = moment.date() + timedelta(days=offset)
        except OverflowError:
            return None
        for interval in entry.on(day)[0]:
            if interval.instants(day)[0] > moment:
                return interval.instants(day)[0]
    return None


def status(
    code: str, entry: _DepotHours, depot: Mapping[str, Any], moment: datetime
) -> dict[str, Any]:
    active = bool(depot["active"])
    intervals, is_exception = entry.on(moment.date())
    current = next(
        (
            pair
            for pair in (i.instants(moment.date()) for i in intervals)
            if pair[0] <= moment < pair[1]
        ),
        None,
    )
    is_open = active and current is not None
    if not active:
        reason = "depot_inactive"
    elif current is not None:
        reason = "open"
    elif not intervals:
        reason = "closed_exception" if is_exception else "closed_day"
    else:
        reason = "outside_hours"
    nxt = None if is_open else next_opening_after(entry, moment)
    return {
        "depot_code": code,
        "depot_active": active,
        "at": format_instant(moment),
        "open": is_open,
        "reason": reason,
        "exception_day": is_exception,
        "opens_at": format_instant(current[0]) if current else None,
        "closes_at": format_instant(current[1]) if current else None,
        "seconds_until_close": int((current[1] - moment).total_seconds())
        if is_open and current
        else None,
        "next_opening_at": format_instant(nxt) if nxt else None,
        "seconds_until_opening": int((nxt - moment).total_seconds()) if nxt else None,
    }
