"""Damage analytics support: boundary checks and exact presentation.

The instant check, severity bands, rollup counters and the exact
half-up percent/day figures behind
:mod:`kitward.damage_analytics`, which owns the report assembly;
loading lives in :mod:`kitward.damage_data`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.timeparse import aware_instant
from kitward.trend_support import percent as percent

Instant = datetime | str

# Severity bands over recorded damage-event amounts, in cents.
SEVERITY_BANDS = (
    ("minor", 0, 10_000),
    ("moderate", 10_000, 50_000),
    ("major", 50_000, 200_000),
    ("severe", 200_000, None),
)
MAX_MONTHS = 600
COUNTERS = [
    "inspections",
    "failed_inspections",
    "inspection_damage_cents",
    "damage_events",
    "charge_gross_cents",
    "charge_credits_cents",
    "claims",
    "claimed_cents",
    "assessed_cents",
    "settled_claims",
    "settled_recovery_cents",
    "rentals_returned",
]


def instant(value: Instant, *, field: str) -> datetime:
    """An aware instant; fractional seconds refused, never truncated."""
    return aware_instant(value, field=field, fractional="refuse")


def round2(exact: Fraction) -> float:
    return float(
        (Decimal(exact.numerator) / Decimal(exact.denominator)).quantize(
            Decimal("0.01"), ROUND_HALF_UP
        )
    )


def days(seconds: Fraction) -> float:
    return round2(seconds / 86_400)


def blank() -> dict[str, Any]:
    return dict.fromkeys(COUNTERS, 0)


def finish(entry: dict[str, Any]) -> dict[str, Any]:
    """Derived exact figures shared by every rollup row."""
    entry["charge_net_cents"] = entry["charge_gross_cents"] - entry["charge_credits_cents"]
    entry["fail_percent"] = percent(entry["failed_inspections"], entry["inspections"])
    entry["recovery_percent"] = percent(
        entry["settled_recovery_cents"], entry.get("settled_claimed_cents", 0)
    )
    return entry


def months(start: datetime, end: datetime) -> list[str]:
    keys = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        # The end month counts only when the window reaches into it.
        if (year, month) == (end.year, end.month) and end == end.replace(
            day=1, hour=0, minute=0, second=0
        ):
            break
        keys.append(f"{year:04d}-{month:02d}")
        month += 1
        if month > 12:
            year, month = year + 1, 1
        if len(keys) > MAX_MONTHS:
            raise ValidationError(f"window spans more than {MAX_MONTHS} months", code="bad_window")
    return keys
