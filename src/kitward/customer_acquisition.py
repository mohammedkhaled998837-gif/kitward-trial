"""Customer acquisition: registration, first hire and conversion.

Acquisition is judged at ``as_of`` and reproduces a past instant
exactly. A customer is registered once their register row exists at
or before ``as_of`` (later registrations are excluded and counted,
never read as waiting in the past) and acquired at the checkout of
their first completed rental: the hire must have come back by
``as_of``, so a first hire still out acquires nobody yet, exactly as
retention cohorts measure it. Everyone registered but not acquired
is waiting, however long they have waited.

Two monthly views answer different questions and are kept apart.
Registration cohorts group customers by the UTC month they
registered and follow that group to ``as_of``: how many converted,
how fast (within 30 and 90 days of registering, median and mean
days to first hire), and what their first hires were worth.
Acquisition months group by the UTC month of the first completed
checkout: how many new customers arrived, what their first hires
brought in, and what share of that month's completed-rental revenue
came from new customers rather than returning ones. Months are
zero-filled between the first activity and ``as_of`` so a silent
month reads as zero, not as missing; the month containing ``as_of``
is flagged ``complete: False``. Growth compares the latest complete
acquisition month with the one before it, never the partial month.

Spend is the net of every charge kind recorded at or before
``as_of`` on a completed rental, attributed to its checkout month:
damage credits reduce it, deposit custody and payments never count,
exactly as retention and churn measure spend. A first checkout
recorded before the registration instant is impossible through the
CLI but possible by direct database writes; it is counted and its
negative wait is shown, never clamped to zero. The report is
read-only; what to spend on acquiring the next customer stays the
caller's decision, because no marketing cost is recorded anywhere
in the ledger and none is invented here.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_acquisition_cohort import Customer as _Customer
from kitward.customer_acquisition_cohort import load as _load
from kitward.customer_acquisition_cohort import month_index as _month_index
from kitward.customer_acquisition_support import Instant
from kitward.customer_acquisition_support import checked_limit as _checked_limit
from kitward.customer_acquisition_support import days as _days
from kitward.customer_acquisition_support import evaluation_instant as _evaluation_instant
from kitward.customer_acquisition_support import month_label as _month_label
from kitward.customer_acquisition_support import month_start as _month_start
from kitward.customer_acquisition_support import percent as _percent
from kitward.customer_acquisition_support import presented as _presented
from kitward.customer_acquisition_support import two_decimals as _two_decimals
from kitward.customer_acquisition_support import wait_stats as _wait_stats
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

__all__ = [
    "Instant",
    "acquisition_report",
    "acquisition_rows",
    "customer_acquisition",
]

# Zero-filled months are honest only while the span stays readable;
# beyond fifty years the caller is naming the wrong instant.
_MAX_MONTHS = 600


def _registration_cohorts(customers: list[_Customer], moment: datetime) -> list[dict[str, Any]]:
    grouped: dict[int, list[_Customer]] = {}
    for customer in customers:
        grouped.setdefault(_month_index(customer.registered_at), []).append(customer)
    if not grouped:
        return []
    rows: list[dict[str, Any]] = []
    for index in range(min(grouped), _month_index(moment) + 1):
        group = grouped.get(index, [])
        rows.append(
            {
                "period": _month_label(index),
                "complete": _month_start(index + 1) <= moment,
                "customer_codes": sorted(customer.code for customer in group),
                **_wait_stats(group),
            }
        )
    return rows


def _acquisition_months(
    customers: list[_Customer],
    monthly: dict[int, dict[str, int]],
    moment: datetime,
) -> list[dict[str, Any]]:
    acquired_in: dict[int, list[_Customer]] = {}
    for customer in customers:
        if customer.first_checkout is not None:
            acquired_in.setdefault(_month_index(customer.first_checkout), []).append(customer)
    starts = [index for index in (*acquired_in, *monthly)]
    if not starts:
        return []
    rows: list[dict[str, Any]] = []
    cumulative = 0
    for index in range(min(starts), _month_index(moment) + 1):
        group = acquired_in.get(index, [])
        cumulative += len(group)
        first_hire = sum(customer.first_hire_cents for customer in group)
        bucket = monthly.get(index, {"rentals": 0, "revenue_cents": 0})
        revenue = bucket["revenue_cents"]
        rows.append(
            {
                "period": _month_label(index),
                "complete": _month_start(index + 1) <= moment,
                "acquired_customers": len(group),
                "customer_codes": sorted(customer.code for customer in group),
                "first_hire_revenue_cents": first_hire,
                "average_first_hire_cents": _presented(
                    Fraction(first_hire, len(group)) if group else None
                ),
                "completed_rentals": bucket["rentals"],
                "revenue_cents": revenue,
                "new_customer_revenue_cents": first_hire,
                "returning_customer_revenue_cents": revenue - first_hire,
                "new_customer_share_percent": _percent(first_hire, revenue),
                "cumulative_acquired_customers": cumulative,
            }
        )
    return rows


def _waiting_bands(customers: list[_Customer], moment: datetime) -> dict[str, int]:
    """Waiting customers by how long they have waited at ``as_of``."""
    bands = {
        "within_30_days": 0,
        "31_to_90_days": 0,
        "91_to_365_days": 0,
        "over_365_days": 0,
    }
    for customer in customers:
        if customer.acquired:
            continue
        waited = _days(int((moment - customer.registered_at).total_seconds()))
        if waited <= 30:
            bands["within_30_days"] += 1
        elif waited <= 90:
            bands["31_to_90_days"] += 1
        elif waited <= 365:
            bands["91_to_365_days"] += 1
        else:
            bands["over_365_days"] += 1
    return bands


def _growth(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Latest complete acquisition month against the one before it."""
    complete = [row for row in months if row["complete"]]
    if not complete:
        return {
            "latest_complete_period": None,
            "latest_complete_acquired_customers": None,
            "previous_complete_period": None,
            "previous_complete_acquired_customers": None,
            "growth_percent": None,
        }
    latest = complete[-1]
    previous = complete[-2] if len(complete) >= 2 else None
    growth = None
    if previous is not None and int(previous["acquired_customers"]) > 0:
        change = int(latest["acquired_customers"]) - int(previous["acquired_customers"])
        growth = _two_decimals(Fraction(change * 100, int(previous["acquired_customers"])))
    return {
        "latest_complete_period": latest["period"],
        "latest_complete_acquired_customers": latest["acquired_customers"],
        "previous_complete_period": previous["period"] if previous else None,
        "previous_complete_acquired_customers": (
            previous["acquired_customers"] if previous else None
        ),
        "growth_percent": growth,
    }


def acquisition_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only customer acquisition analysis at ``as_of``.

    ``limit`` keeps only the most recent months in each monthly list
    while ``totals`` always describe every customer. ``as_of`` is an
    aware datetime or ISO-8601 text with an explicit offset;
    fractional seconds are refused (``bad_time``) rather than
    truncated across a month boundary, and a span over 600 months
    is refused (``bad_window``) rather than zero-filled forever.
    """
    checked_limit = _checked_limit(limit)
    moment = _evaluation_instant(as_of)
    customers, monthly, excluded = _load(store, moment)
    cohorts = _registration_cohorts(customers, moment)
    months = _acquisition_months(customers, monthly, moment)
    if len(cohorts) > _MAX_MONTHS or len(months) > _MAX_MONTHS:
        raise ValidationError(
            "acquisition span exceeds 600 months; name an earlier as_of",
            code="bad_window",
        )
    acquired = [customer for customer in customers if customer.acquired]
    waits = [_days(customer.wait_seconds or 0) for customer in acquired]
    repeat = sum(1 for customer in acquired if customer.completed_rentals >= 2)
    revenue = sum(bucket["revenue_cents"] for bucket in monthly.values())
    stats = _wait_stats(customers)
    totals = {
        **stats,
        "excluded_not_yet_registered_count": excluded,
        "acquired_before_registration_count": sum(1 for wait in waits if wait < 0),
        "fastest_days_to_first_hire": _presented(min(waits) if waits else None),
        "slowest_days_to_first_hire": _presented(max(waits) if waits else None),
        "repeat_customers": repeat,
        "repeat_rate_percent": _percent(repeat, len(acquired)),
        "completed_rentals": sum(customer.completed_rentals for customer in customers),
        "revenue_cents": revenue,
        "new_customer_share_percent": _percent(stats["first_hire_revenue_cents"], revenue),
        "waiting_by_age": _waiting_bands(customers, moment),
        **_growth(months),
    }
    return {
        "as_of": format_instant(moment),
        "registration_cohorts": (
            cohorts[-checked_limit:] if checked_limit is not None else cohorts
        ),
        "acquisition_months": (months[-checked_limit:] if checked_limit is not None else months),
        "totals": totals,
    }


def customer_acquisition(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One customer's acquisition facts; unknown codes are refused.

    A customer registered after ``as_of`` is ``bad_time`` rather
    than waiting, because at that instant they did not exist yet.
    """
    code = require_code(customer_code, field="customer_code")
    moment = _evaluation_instant(as_of)
    customers, _monthly, _excluded = _load(store, moment)
    for customer in customers:
        if customer.code != code:
            continue
        wait = customer.wait_seconds
        return {
            "as_of": format_instant(moment),
            "customer_code": customer.code,
            "status": "acquired" if customer.acquired else "waiting",
            "registered_at": format_instant(customer.registered_at),
            "acquired_at": (
                format_instant(customer.first_checkout)
                if customer.first_checkout is not None
                else None
            ),
            "days_to_first_hire": _presented(_days(wait) if wait is not None else None),
            "waiting_days": (
                None
                if customer.acquired
                else _presented(_days(int((moment - customer.registered_at).total_seconds())))
            ),
            "first_hire_cents": (customer.first_hire_cents if customer.acquired else None),
            "completed_rentals": customer.completed_rentals,
            "spend_cents": customer.spend_cents,
            "repeat_customer": customer.completed_rentals >= 2,
        }
    row = store.fetch_one("SELECT created_at FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    raise ValidationError(f"customer {code!r} was not registered yet at as_of", code="bad_time")


def acquisition_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten an acquisition report to one row per acquisition month.

    Refuses mappings that did not come from :func:`acquisition_report`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    months = report.get("acquisition_months") if isinstance(report, Mapping) else None
    if not isinstance(months, list) or not all(
        isinstance(row, Mapping)
        and "period" in row
        and "acquired_customers" in row
        and "cumulative_acquired_customers" in row
        for row in months
    ):
        raise ValidationError("report did not come from acquisition_report", code="bad_report")
    return [
        {
            "period": row["period"],
            "complete": row["complete"],
            "acquired_customers": row["acquired_customers"],
            "first_hire_revenue_cents": row["first_hire_revenue_cents"],
            "average_first_hire_cents": row["average_first_hire_cents"],
            "completed_rentals": row["completed_rentals"],
            "revenue_cents": row["revenue_cents"],
            "new_customer_revenue_cents": row["new_customer_revenue_cents"],
            "returning_customer_revenue_cents": row["returning_customer_revenue_cents"],
            "new_customer_share_percent": row["new_customer_share_percent"],
            "cumulative_acquired_customers": row["cumulative_acquired_customers"],
        }
        for row in months
    ]
