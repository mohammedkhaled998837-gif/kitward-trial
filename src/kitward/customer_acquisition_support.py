"""Support layer for the customer acquisition report.

Boundary checks (the evaluation instant and the row cap), exact
half-up presentation, UTC month framing, and conversion-speed
statistics over one group of registered customers. The report
assembly in :mod:`kitward.customer_acquisition` builds on these;
cohort loading lives in :mod:`kitward.customer_acquisition_cohort`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as DAY_SECONDS
from kitward.customer_acquisition_cohort import Customer
from kitward.markers import evaluation_instant_fn
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import median_fraction as median
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as two_decimals

evaluation_instant = evaluation_instant_fn("as_of must carry an explicit offset")


def month_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def month_start(index: int) -> datetime:
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=timezone.utc)


def days(seconds: int) -> Fraction:
    return Fraction(seconds, DAY_SECONDS)


def presented(value: Fraction | None) -> float | None:
    return two_decimals(value) if value is not None else None


def wait_stats(customers: list[Customer]) -> dict[str, Any]:
    """Conversion speed over one group of registered customers."""
    acquired = [customer for customer in customers if customer.acquired]
    waits = [days(customer.wait_seconds or 0) for customer in acquired]
    # A negative wait is a data inconsistency, not a fast conversion.
    within_30 = sum(1 for wait in waits if 0 <= wait <= 30)
    within_90 = sum(1 for wait in waits if 0 <= wait <= 90)
    first_hire = sum(customer.first_hire_cents for customer in acquired)
    return {
        "registered_customers": len(customers),
        "acquired_customers": len(acquired),
        "waiting_customers": len(customers) - len(acquired),
        "conversion_percent": percent(len(acquired), len(customers)),
        "acquired_within_30_days": within_30,
        "within_30_days_percent": percent(within_30, len(customers)),
        "acquired_within_90_days": within_90,
        "within_90_days_percent": percent(within_90, len(customers)),
        "median_days_to_first_hire": presented(median(waits)),
        "mean_days_to_first_hire": presented(Fraction(sum(waits), len(waits)) if waits else None),
        "first_hire_revenue_cents": first_hire,
        "average_first_hire_cents": presented(
            Fraction(first_hire, len(acquired)) if acquired else None
        ),
    }
