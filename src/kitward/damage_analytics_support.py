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

from kitward.timeparse import MAX_MONTHS as MAX_MONTHS
from kitward.timeparse import Instant as Instant
from kitward.timeparse import aware_instant, month_labels
from kitward.trend_support import percent as percent

# Severity bands over recorded damage-event amounts, in cents.
SEVERITY_BANDS = (
    ("minor", 0, 10_000),
    ("moderate", 10_000, 50_000),
    ("major", 50_000, 200_000),
    ("severe", 200_000, None),
)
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
    # The end month counts only when the window reaches into it.
    reaches_end_month = end != end.replace(day=1, hour=0, minute=0, second=0)
    return month_labels(start, end, include_end_month=reaches_end_month, max_months=MAX_MONTHS)
