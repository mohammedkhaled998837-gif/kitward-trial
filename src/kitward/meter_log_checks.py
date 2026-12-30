"""Boundary checks and row reading for the meter log.

Recording, listing and usage reporting live in :mod:`kitward.meter_log`;
the typed instant checks, the reading caps and the shared row reads they
use live here so each operation validates its inputs exactly one way.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import UTC as UTC
from kitward.validation import checked_instant as _checked_instant

READING_SOURCES: tuple[str, ...] = ("manual", "return", "service", "fuel", "other")

# A reading is a physical counter. The caps keep absurd input (a stray
# extra digit, a cents figure pasted into the wrong field) a typed refusal
# instead of a value SQLite cannot store or a report nobody can sanity
# check: a trillion hours, and ten thousand litres in one fill.
MAX_METER_HOURS = 10**12
MAX_FUEL_MILLILITRES = 10_000_000

READING_SELECT = (
    "SELECT meter_readings.*, assets.code AS asset_code, "
    "assets.meter_hours AS asset_meter_hours, assets.status AS asset_status "
    "FROM meter_readings JOIN assets ON assets.id = meter_readings.asset_id"
)


def checked_instant(value: datetime | None, *, field: str) -> datetime:
    if value is None:
        return utc_now()
    checked = _checked_instant(
        value,
        field=field,
        aware_message=f"{field} must be a timezone-aware datetime",
        fractional_message=f"{field} must be a whole second; fractional seconds are not stored",
        offset_message=f"{field} must carry a UTC offset",
        fractional_first=True,
    )
    return checked.astimezone(UTC)


def checked_bound(value: datetime | None, *, field: str) -> datetime | None:
    if value is None:
        return None
    return checked_instant(value, field=field)


def reading_row(store: Store, reading_id: int) -> dict[str, Any]:
    row = store.fetch_one(READING_SELECT + " WHERE meter_readings.id = ?", (reading_id,))
    if row is None:  # pragma: no cover - the row was just inserted
        raise ValidationError(f"meter reading {reading_id} vanished", code="bad_reading")
    return row


def latest_reading(store: Store, asset_id: int) -> dict[str, Any] | None:
    return store.fetch_one(
        "SELECT * FROM meter_readings WHERE asset_id = ? "
        "ORDER BY recorded_at DESC, id DESC LIMIT 1",
        (asset_id,),
    )
