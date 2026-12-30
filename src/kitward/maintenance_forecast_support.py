"""Support helpers for the maintenance forecast report.

Instant boundary checking, the meter trend rate, and the estimated
cost from completed maintenance history live here; the report module
keeps validation of the window arguments, cohort loading, and report
assembly.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.timeparse import _FRACTIONAL as _FRACTIONAL
from kitward.timeparse import UTC as UTC
from kitward.timeparse import Instant as Instant
from kitward.timeparse import parse_instant


def checked_instant(value: Instant | None, *, field: str) -> datetime:
    result = markers.checked_moment(
        value,
        field=field,
        fractional_message=f"{field} must be a whole second",
        fractional_regex=True,
        naive_message=f"{field} must be a timezone-aware datetime",
        naive_mode="naive",
        now_if_none=True,
        micro_message=f"{field} must be a whole second",
    )
    assert result is not None  # None defaults to now
    return result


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
