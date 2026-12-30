"""Customer retention cohorts by first completed hire.

A customer's cohort is the UTC month of their first completed
rental's checkout, judged at ``as_of``: the rental must have come
back by then, so a hire still out acquires nobody yet and a return
recorded after ``as_of`` is invisible. Re-running for a past instant
therefore reproduces that instant's cohorts exactly. Customers with
no completed rental are ``never_rented`` and sit outside every
cohort; customers registered after ``as_of`` are excluded and
counted separately rather than read as never-rented in the past.

Each cohort row is a retention curve. Cell ``offset`` covers the UTC
month ``offset`` months after the cohort month; a customer is
retained in that cell when at least one of their completed rentals
was checked out in it. Offset 0 is 100% by construction and is shown
anyway, so the curve's denominator is never in doubt. The cell for
the month containing ``as_of`` is flagged ``complete: False``
because the month has not finished; earlier cells are complete only
once their month has fully elapsed by ``as_of``. ``by_offset``
aggregates complete cells only, weighted by cohort size, so a
half-finished current month never drags the headline curve down.

Spend beside retention is the net of every charge kind recorded at
or before ``as_of`` on the cell's completed rentals, attributed to
the checkout month even when a charge was recorded later: damage
credits reduce it, deposit custody and payments never count, exactly
as churn and loyalty tiers measure spend. A customer counts as a
repeat customer when their completed rentals span at least two
distinct checkout months. The report is read-only and writes
nothing; what to do about a fading cohort stays the caller's
decision.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_acquisition_cohort import _completed_rentals, _customers
from kitward.customer_retention_curves import by_offset as _by_offset
from kitward.customer_retention_curves import cohort_rows as _cohort_rows
from kitward.customer_retention_curves import percent as _percent
from kitward.customer_segments_support import evaluation_instant as _evaluation_instant
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import rounded as _two_decimals
from kitward.validation import _shown_value

Instant = datetime | str

_COHORT = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def retention_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only monthly retention cohorts at ``as_of``.

    Cohorts are listed oldest first; ``limit`` keeps only the most
    recent cohorts in the list while ``by_offset`` and ``totals``
    always describe every cohort. ``as_of`` is an aware datetime or
    ISO-8601 text with an explicit offset; fractional seconds are
    refused (``bad_time``) rather than truncated across a month
    boundary.
    """
    checked_limit = _checked_limit(limit)
    moment = _evaluation_instant(as_of)
    as_of_text = format_instant(moment)
    rows, active_months = _cohort_rows(_completed_rentals(store, as_of_text), moment)

    registered_codes: set[str] = set()
    excluded = 0
    for customer in _customers(store):
        if str(customer["registered_at"]) <= as_of_text:
            registered_codes.add(str(customer["customer_code"]))
        else:
            excluded += 1
    registered = len(registered_codes)
    cohort_customers = sum(int(row["cohort_size"]) for row in rows)
    repeat = sum(int(row["repeat_customers"]) for row in rows)
    spend = sum(int(row["spend_cents"]) for row in rows)
    active_total = sum(len(months) for months in active_months.values())
    return {
        "as_of": as_of_text,
        "cohorts": rows[-checked_limit:] if checked_limit is not None else rows,
        "by_offset": _by_offset(rows),
        "totals": {
            "customer_count": registered,
            "cohort_customer_count": cohort_customers,
            "never_rented_count": len(registered_codes - active_months.keys()),
            "excluded_not_yet_registered_count": excluded,
            "cohort_count": len(rows),
            "completed_rentals": sum(int(row["rentals"]) for row in rows),
            "spend_cents": spend,
            "repeat_customers": repeat,
            "repeat_rate_percent": _percent(repeat, cohort_customers),
            "average_active_months": (
                _two_decimals(Fraction(active_total, cohort_customers))
                if cohort_customers
                else None
            ),
            "spend_per_cohort_customer_cents": (
                _two_decimals(Fraction(spend, cohort_customers)) if cohort_customers else None
            ),
        },
    }


def cohort_retention(
    store: Store,
    cohort: str,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One cohort's retention curve; unknown cohorts are refused.

    ``cohort`` is a UTC month label such as ``2026-01``. A malformed
    label is ``bad_cohort`` and a well-formed month nobody was
    acquired in is ``cohort_not_found``, never an empty curve.
    """
    if not isinstance(cohort, str) or not _COHORT.match(cohort):
        raise ValidationError(
            f"cohort must be a month label like 2026-01, got {_shown_value(cohort)}",
            code="bad_cohort",
        )
    report = retention_report(store, as_of=as_of)
    for row in report["cohorts"]:
        if row["cohort"] == cohort:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"cohort {cohort!r} has no customers", code="cohort_not_found")


def retention_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a retention report to one row per cohort cell.

    Refuses mappings that did not come from :func:`retention_report`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    cohorts = report.get("cohorts") if isinstance(report, Mapping) else None
    if not isinstance(cohorts, list) or not all(
        isinstance(row, Mapping) and "cohort" in row and isinstance(row.get("cells"), list)
        for row in cohorts
    ):
        raise ValidationError("report did not come from retention_report", code="bad_report")
    return [
        {
            "cohort": row["cohort"],
            "cohort_size": row["cohort_size"],
            "offset": cell["offset"],
            "period": cell["period"],
            "complete": cell["complete"],
            "retained_customers": cell["retained_customers"],
            "retention_percent": cell["retention_percent"],
            "rentals": cell["rentals"],
            "spend_cents": cell["spend_cents"],
        }
        for row in cohorts
        for cell in row["cells"]
    ]
