"""Support helpers for the maintenance forecast report.

Instant boundary checking, the meter trend rate, and the estimated
cost from completed maintenance history live here; the report module
keeps validation of the window arguments, cohort loading, and report
assembly.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.store import utc_now
from kitward.timeparse import parse_instant

UTC = timezone.utc
Instant = datetime | str

_FRACTIONAL = re.compile(r"\.\d")


def checked_instant(value: Instant | None, *, field: str) -> datetime:
    if value is None:
        return utc_now()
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


def mean_cents(costs: list[int]) -> int:
    """Mean of whole cents, half-up, so estimates stay exact integers."""
    mean = Decimal(sum(costs)) / Decimal(len(costs))
    return int(mean.quantize(Decimal("1"), ROUND_HALF_UP))


def trend(
    readings: list[dict[str, Any]],
) -> tuple[int, int, Fraction | None]:
    """Readings, hours gained and the exact hours-per-second rate.

    The rate runs first-to-last reading; it is ``None`` when there is
    nothing to divide by or the meter never moved, which the caller
    reports rather than projecting from.
    """
    if len(readings) < 2:
        return len(readings), 0, None
    first, last = readings[0], readings[-1]
    elapsed = int(
        (
            parse_instant(str(last["recorded_at"])) - parse_instant(str(first["recorded_at"]))
        ).total_seconds()
    )
    gained = int(last["meter_hours"]) - int(first["meter_hours"])
    if elapsed <= 0 or gained <= 0:
        return len(readings), max(gained, 0), None
    return len(readings), gained, Fraction(gained, elapsed)


def estimate(
    asset_id: int,
    kind: str,
    history: list[dict[str, Any]],
) -> tuple[int | None, str, int, int | None]:
    """Estimated cents, basis, sample size and most recent sample cost."""
    lowered = kind.lower()
    steps = (
        (
            "asset_kind",
            [
                row
                for row in history
                if int(row["asset_id"]) == asset_id and str(row["kind"]).lower() == lowered
            ],
        ),
        ("fleet_kind", [row for row in history if str(row["kind"]).lower() == lowered]),
        ("asset_any", [row for row in history if int(row["asset_id"]) == asset_id]),
    )
    for basis, rows in steps:
        if rows:
            costs = [int(row["cost_cents"]) for row in rows]
            return mean_cents(costs), basis, len(rows), int(rows[-1]["cost_cents"])
    return None, "none", 0, None
