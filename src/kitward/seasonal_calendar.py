"""Seasonal calendar validation: the caller's mapping, checked once.

A calendar is one ``seasons`` list of half-open UTC date ranges
``[starts_on, ends_on)`` with unique names and a whole-number
percent from -90 to 200, never zero. Seasons must not overlap — a
date carrying two percents would make the price depend on list
order. Validation returns the seasons sorted by start date, so
every reader judges a day against the same order. The calendar
itself lives with the caller; nothing here is stored.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import pairwise
from typing import Any

from kitward.errors import ValidationError
from kitward.money import percent_of
from kitward.validation import _shown_value, require_int, require_text

SEASON_FIELDS = frozenset({"name", "starts_on", "ends_on", "percent"})
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_SEASONS = 366
MAX_SEASON_DAYS = 3660


@dataclass(frozen=True)
class Season:
    name: str
    starts_on: date
    ends_on: date
    percent: int

    def covers(self, day: date) -> bool:
        return self.starts_on <= day < self.ends_on

    def seasonal_daily_rate_cents(self, standard_daily_rate_cents: int) -> int:
        if self.percent > 0:
            return standard_daily_rate_cents + percent_of(standard_daily_rate_cents, self.percent)
        return standard_daily_rate_cents - percent_of(standard_daily_rate_cents, -self.percent)

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "starts_on": self.starts_on.isoformat(),
            "ends_on": self.ends_on.isoformat(),
            "percent": self.percent,
            "days": (self.ends_on - self.starts_on).days,
        }


def unknown_names(raw: Mapping[Any, Any], known: Any) -> list[str]:
    """Unknown keys rendered for a refusal, ordered by rendered name.

    Keys need not be text; sorting mixed types would crash raw, so
    order by the rendered name, and describe huge keys rather than
    echoing them whole.
    """

    def shown(key: Any) -> str:
        return key if isinstance(key, str) and len(key) <= 60 else _shown_value(key)

    return [shown(key) for key in sorted(set(raw) - set(known), key=shown)]


def checked_date(value: Any, *, field: str) -> date:
    """A season boundary: a ``date`` or strict ``YYYY-MM-DD`` text.

    A ``datetime`` is refused rather than truncated to its date: which
    date it means depends on its offset, and guessing would move the
    season boundary by a day for callers east or west of UTC.
    """
    if isinstance(value, datetime):
        raise ValidationError(f"{field} must be a date, not a datetime: {value!r}", code="bad_date")
    if isinstance(value, date):
        return value
    if isinstance(value, str) and DATE.match(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            pass
    raise ValidationError(
        f"{field} must be a YYYY-MM-DD date, got {_shown_value(value)}", code="bad_date"
    )


def checked_season(raw: Any, *, position: int) -> Season:
    if not isinstance(raw, Mapping):
        raise ValidationError(
            f"season {position} must be a mapping, got {_shown_value(raw)}",
            code="bad_seasonal_calendar",
        )
    unknown = unknown_names(raw, SEASON_FIELDS)
    if unknown:
        raise ValidationError(
            f"season {position} has unknown fields: {', '.join(unknown)}",
            code="unknown_field",
        )
    missing = sorted(SEASON_FIELDS - set(raw))
    if missing:
        raise ValidationError(
            f"season {position} is missing fields: {', '.join(missing)}",
            code="bad_seasonal_calendar",
        )
    name = require_text(raw["name"], field="season name", max_length=80)
    starts_on = checked_date(raw["starts_on"], field="starts_on")
    ends_on = checked_date(raw["ends_on"], field="ends_on")
    if ends_on <= starts_on:
        raise ValidationError(
            f"season {name!r} ends on or before it starts "
            f"({starts_on.isoformat()} to {ends_on.isoformat()})",
            code="bad_seasonal_calendar",
        )
    if (ends_on - starts_on).days > MAX_SEASON_DAYS:
        raise ValidationError(
            f"season {name!r} runs longer than {MAX_SEASON_DAYS} days",
            code="bad_seasonal_calendar",
        )
    percent = require_int(raw["percent"], field="percent", minimum=-90, maximum=200)
    if percent == 0:
        raise ValidationError(
            f"season {name!r} has percent 0, which adjusts nothing",
            code="bad_seasonal_calendar",
        )
    return Season(name=name, starts_on=starts_on, ends_on=ends_on, percent=percent)


def validated(calendar: Mapping[str, Any]) -> tuple[Season, ...]:
    if not isinstance(calendar, Mapping):
        raise ValidationError(
            "seasonal calendar must be a mapping with a seasons list, "
            f"got {_shown_value(calendar)}",
            code="bad_seasonal_calendar",
        )
    unknown = unknown_names(calendar, {"seasons"})
    if unknown:
        raise ValidationError(
            f"seasonal calendar has unknown fields: {', '.join(unknown)}",
            code="unknown_field",
        )
    raw_seasons = calendar.get("seasons", [])
    if isinstance(raw_seasons, (str, bytes)) or not isinstance(raw_seasons, Sequence):
        raise ValidationError(
            f"seasons must be a list of season mappings, got {_shown_value(raw_seasons)}",
            code="bad_seasonal_calendar",
        )
    if len(raw_seasons) > MAX_SEASONS:
        raise ValidationError(
            f"a calendar names at most {MAX_SEASONS} seasons, got {len(raw_seasons)}",
            code="bad_seasonal_calendar",
        )
    seasons = [checked_season(raw, position=index + 1) for index, raw in enumerate(raw_seasons)]
    seen_names: set[str] = set()
    for season in seasons:
        if season.name in seen_names:
            raise ValidationError(
                f"season name {season.name!r} is defined more than once",
                code="bad_seasonal_calendar",
            )
        seen_names.add(season.name)
    ordered = sorted(seasons, key=lambda season: (season.starts_on, season.ends_on))
    for earlier, later in pairwise(ordered):
        if later.starts_on < earlier.ends_on:
            raise ValidationError(
                f"seasons {earlier.name!r} and {later.name!r} overlap: "
                f"{earlier.starts_on.isoformat()} to {earlier.ends_on.isoformat()} "
                f"against {later.starts_on.isoformat()} to {later.ends_on.isoformat()}",
                code="seasonal_overlap",
            )
    return tuple(ordered)
