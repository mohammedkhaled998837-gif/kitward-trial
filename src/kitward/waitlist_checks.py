"""Boundary checks for the waitlist operations.

Split from :mod:`kitward.waitlist` at the checks seam: register row
loading with typed not-found, and the hand-checked choice, note and
instant validation the queue operations share. Nothing here writes;
the operations in :mod:`kitward.waitlist` own every transaction.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from kitward.errors import ValidationError
from kitward.selection import asset_row as asset_row
from kitward.selection import customer_row as customer_row
from kitward.validation import checked_choice as checked_choice
from kitward.validation import checked_optional_text as checked_optional_text


def require_instant(value: datetime, field: str) -> datetime:
    """Refuse non-datetimes, broken offsets and fractional seconds typed.

    The offender is never rendered: formatting an integer with thousands
    of digits crashes raw instead of refusing. A tzinfo whose
    ``utcoffset()`` returns None is naive in effect and would silently
    read as local time; one that raises, returns a non-timedelta or
    claims a day-wide offset is broken, and comparing or formatting it
    crashes raw. Stored instants have second precision; truncating a
    fractional instant would silently move the window or sweep moment.
    """
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(f"{field} must be an aware datetime", code="bad_time")
    try:
        offset = value.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(f"{field} must be an aware datetime", code="bad_time") from exc
    if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(hours=24):
        raise ValidationError(f"{field} must be an aware datetime", code="bad_time")
    try:
        value.astimezone(timezone.utc)
    except OverflowError as exc:
        # The UTC equivalent leaves the representable range, so the
        # instant could never be stored or compared safely.
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc
    if value.microsecond:
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    return value
