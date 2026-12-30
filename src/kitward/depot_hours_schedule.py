"""Parsing and validation of caller-held depot opening schedules.

Split from :mod:`kitward.depot_hours` at the schedule seam: this
module turns the caller's mapping into typed intervals and refuses
malformed hours; judging whether a depot is open lives there.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date as calendar_date
from datetime import datetime, time, timedelta
from typing import Any

from kitward.errors import ValidationError
from kitward.markers import stored_moment
from kitward.store import UTC
from kitward.timeparse import parse_date
from kitward.validation import _shown_value, require_code

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_CLOCK = re.compile(r"^(\d{2}):(\d{2})$")


@dataclass(frozen=True)
class _Interval:
    """One opening, as minutes from UTC midnight, half-open."""

    opens: int
    closes: int

    def pair(self) -> list[str]:
        return [f"{m // 60:02d}:{m % 60:02d}" for m in (self.opens, self.closes)]

    def instants(self, day: calendar_date) -> tuple[datetime, datetime]:
        midnight = datetime.combine(day, time.min, tzinfo=UTC)
        return midnight + timedelta(minutes=self.opens), midnight + timedelta(minutes=self.closes)


@dataclass(frozen=True)
class _DepotHours:
    weekly: tuple[tuple[_Interval, ...], ...]  # index 0 is Monday
    exceptions: Mapping[calendar_date, tuple[_Interval, ...]]

    def on(self, day: calendar_date) -> tuple[tuple[_Interval, ...], bool]:
        """The day's intervals and whether an exception supplied them."""
        if day in self.exceptions:
            return self.exceptions[day], True
        return self.weekly[day.weekday()], False


def _bad(message: str, code: str = "bad_hours") -> ValidationError:
    return ValidationError(message, code=code)


def _clock(value: Any, *, field: str, midnight: bool) -> int:
    match = _CLOCK.match(value.strip()) if isinstance(value, str) else None
    if match is None:
        raise _bad(f"{field} must be HH:MM, got {_shown_value(value)}")
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59 or hour > 24 or (hour == 24 and (minute or not midnight)):
        raise _bad(f"{field} is not a time of day: {_shown_value(value)}")
    return hour * 60 + minute


def _unknown_names(raw: Mapping[Any, Any], known: Any) -> list[str]:
    """Unknown keys rendered for a refusal, ordered by rendered name.

    Keys need not be text; sorting mixed types would crash raw, so
    order by the rendered name, and describe huge keys rather than
    echoing them whole.
    """
    return sorted(
        key if isinstance(key, str) and len(key) <= 60 else _shown_value(key)
        for key in set(raw) - set(known)
    )


def _intervals(value: Any, *, field: str) -> tuple[_Interval, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise _bad(f"{field} must be a list of [opens, closes] pairs")
    if len(value) > 24:
        raise _bad(f"{field} has more than 24 intervals")
    parsed: list[_Interval] = []
    for index, pair in enumerate(value):
        where = f"{field}[{index}]"
        if isinstance(pair, (str, bytes)) or not isinstance(pair, Sequence) or len(pair) != 2:
            raise _bad(f"{where} must be an [opens, closes] pair")
        opens = _clock(pair[0], field=f"{where} opens", midnight=False)
        closes = _clock(pair[1], field=f"{where} closes", midnight=True)
        if closes <= opens:
            raise _bad(
                f"{where} closes at or before it opens; overnight hours belong to the next day"
            )
        parsed.append(_Interval(opens, closes))
    merged: list[_Interval] = []
    for interval in sorted(parsed, key=lambda item: (item.opens, item.closes)):
        if merged and interval.opens < merged[-1].closes:
            raise _bad(
                f"{field} has overlapping intervals {merged[-1].pair()} and {interval.pair()}",
                "hours_overlap",
            )
        if merged and interval.opens == merged[-1].closes:
            merged[-1] = _Interval(merged[-1].opens, interval.closes)
        else:
            merged.append(interval)
    return tuple(merged)


def _schedule(hours: Any) -> dict[str, _DepotHours]:
    if not isinstance(hours, Mapping) or len(hours) > 1000:
        raise _bad("hours must be a mapping of at most 1000 depot codes to weekly hours")
    schedule: dict[str, _DepotHours] = {}
    for raw_code, entry in hours.items():
        code = require_code(raw_code, field="depot code")
        if code in schedule or not isinstance(entry, Mapping):
            raise _bad(f"hours[{code!r}] must appear once and be a mapping")
        unknown = _unknown_names(entry, {"weekly", "exceptions"})
        if unknown:
            raise _bad(
                f"hours[{code!r}] has unknown fields: {', '.join(unknown)}",
                "unknown_field",
            )
        weekly_raw = entry.get("weekly")
        if not isinstance(weekly_raw, Mapping):
            raise _bad(f"hours[{code!r}].weekly must map weekdays to intervals")
        unknown_days = _unknown_names(weekly_raw, WEEKDAYS)
        if unknown_days:
            raise _bad(f"hours[{code!r}].weekly has unknown weekdays: {', '.join(unknown_days)}")
        weekly = tuple(
            _intervals(weekly_raw.get(day, []), field=f"hours[{code!r}].weekly.{day}")
            for day in WEEKDAYS
        )
        exceptions_raw = entry.get("exceptions", {})
        if not isinstance(exceptions_raw, Mapping) or len(exceptions_raw) > 3660:
            raise _bad(f"hours[{code!r}].exceptions must map at most 3660 dates to intervals")
        exceptions: dict[calendar_date, tuple[_Interval, ...]] = {}
        for raw_day, day_intervals in exceptions_raw.items():
            if isinstance(raw_day, datetime) or not isinstance(raw_day, (str, calendar_date)):
                raise _bad(f"hours[{code!r}].exceptions keys must be YYYY-MM-DD", "bad_date")
            day = (
                parse_date(raw_day, field="exception date") if isinstance(raw_day, str) else raw_day
            )
            if day in exceptions:
                raise _bad(f"hours[{code!r}].exceptions repeats {day.isoformat()}")
            exceptions[day] = _intervals(
                day_intervals, field=f"hours[{code!r}].exceptions.{day.isoformat()}"
            )
        schedule[code] = _DepotHours(weekly, exceptions)
    return schedule


def _instant(value: datetime | str | None) -> datetime:
    # Shared instant law: fractional, naive, offset-less or broken
    # tzinfo and unrepresentable instants refuse typed, unrendered.
    return stored_moment(value, field="at")


def _day(value: calendar_date | str) -> calendar_date:
    if isinstance(value, str):
        return parse_date(value, field="on_date")
    if isinstance(value, datetime) or not isinstance(value, calendar_date):
        raise _bad("on_date must be a date like 2026-01-05", "bad_date")
    return value
