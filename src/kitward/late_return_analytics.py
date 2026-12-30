"""Late returns: who brings equipment back late, by how much, at what cost.

Read-only; the cohort is rentals returned in the half-open window
``[starts_at, ends_at)`` on ``rentals.returned_at``, whenever they
were checked out or due. Rentals still out past due at ``ends_at``
are reported separately as ``still_out_overdue``: the live chase
list, not history.

Two lateness figures are kept apart. ``late_seconds`` is the raw
overrun ``returned_at - due_at`` floored at zero, so a return one
hour late has 3,600 late seconds although nobody is charged.
``late_days`` is the billable figure exactly as the return path
computes it: whole days past the due instant plus the two-hour
grace, rounded up. A rental is ``late`` at one billable day or more
and ``within_grace`` when it came back after due but inside grace.

Money is exact integer cents. ``late_charged_cents`` is what the
ledger holds in ``late`` charges; ``late_expected_cents`` is the
standard rule, billable days times the lines' snapshotted daily
rates. ``late_variance_cents`` is negative when fees were waived and
positive when extra charges were added by hand; it is reported,
never explained away. A rental with no lines expects zero and counts
in ``unattributed_rentals``.

Depot/category attribution follows the first line ordered by depot
code then asset code, as in the revenue reports, so those rows sum
to the cohort exactly: a stated convention, while the customer view
needs none and is the primary ranking. Percentages and means are two
decimals half-up, ``None`` over a zero denominator; even-count
medians are exact and can end in ``.5``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.errors import ValidationError
from kitward.late_return_analytics_data import _cohort, _still_out_overdue
from kitward.late_return_analytics_support import BUCKETS as _BUCKETS
from kitward.late_return_analytics_support import WEEKDAYS as _WEEKDAYS
from kitward.late_return_analytics_support import Instant
from kitward.late_return_analytics_support import checked_limit as _checked_limit
from kitward.late_return_analytics_support import grouped as _grouped
from kitward.late_return_analytics_support import known_code as _known_code
from kitward.late_return_analytics_support import moment as _moment
from kitward.late_return_analytics_support import months as _months
from kitward.late_return_analytics_support import percent as _percent
from kitward.late_return_analytics_support import summarise as _summarise
from kitward.rentals import LATE_GRACE
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code


def late_return_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only late-return analytics for returns in the window.

    Filters narrow the cohort: ``customer_code`` to one customer,
    ``depot_code``/``category_code`` to rentals whose first line (see
    module docstring) sits at that depot or in that category.
    ``limit`` caps the per-customer ranking only; totals, buckets and
    every other grouping always cover the whole filtered cohort.
    Unknown filter codes are typed not-found errors, never an empty
    report that reads as a quiet period.
    """
    start = _moment(starts_at, field="starts_at")
    end = _moment(ends_at, field="ends_at")
    if end <= start:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    months = _months(start, end)
    checked_limit = _checked_limit(limit)
    customer = _known_code(store, "customers", customer_code, field="customer")
    depot = _known_code(store, "depots", depot_code, field="depot")
    category = _known_code(store, "categories", category_code, field="category")

    entries = _cohort(store, start, end)
    if customer is not None:
        entries = [entry for entry in entries if entry["customer_code"] == customer]
    if depot is not None:
        entries = [entry for entry in entries if entry["depot_code"] == depot]
    if category is not None:
        entries = [entry for entry in entries if entry["category_code"] == category]

    totals = _summarise(entries)
    totals["unattributed_rentals"] = sum(1 for entry in entries if entry["depot_code"] is None)
    totals["early_count"] = sum(1 for entry in entries if entry["early_seconds"] > 0)
    totals["total_early_seconds"] = sum(entry["early_seconds"] for entry in entries)

    buckets = []
    for name, low, high in _BUCKETS:
        members = [
            entry
            for entry in entries
            if entry["late_days"] >= low and (high is None or entry["late_days"] < high)
        ]
        buckets.append(
            {
                "bucket": name,
                "returned_count": len(members),
                "share_percent": _percent(len(members), len(entries)),
                "total_late_days": sum(entry["late_days"] for entry in members),
                "late_charged_cents": sum(entry["late_charged_cents"] for entry in members),
            }
        )

    by_customer = []
    customers: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        customers.setdefault(entry["customer_code"], []).append(entry)
    for code, members in customers.items():
        by_customer.append(
            {
                "customer_code": code,
                "customer_name": members[0]["customer_name"],
                "customer_contact": members[0]["customer_contact"],
                "blocked": members[0]["blocked"],
                **_summarise(members),
            }
        )
    by_customer.sort(
        key=lambda row: (-row["late_count"], -row["total_late_days"], row["customer_code"])
    )
    repeat_offenders = [
        {
            "customer_code": row["customer_code"],
            "late_count": row["late_count"],
            "total_late_days": row["total_late_days"],
            "late_charged_cents": row["late_charged_cents"],
        }
        for row in by_customer
        if row["late_count"] >= 2
    ]

    month_rows = []
    for label, month_start, month_end in months:
        members = [entry for entry in entries if month_start <= entry["returned_at"] < month_end]
        month_rows.append(
            {
                "month": label,
                "starts_at": format_instant(month_start),
                "ends_at": format_instant(month_end),
                **_summarise(members),
            }
        )
    weekday_rows = []
    for index, name in enumerate(_WEEKDAYS):
        members = [entry for entry in entries if entry["returned_at"].weekday() == index]
        weekday_rows.append({"weekday": name, **_summarise(members)})

    worst = sorted(
        (entry for entry in entries if entry["late"]),
        key=lambda entry: (-entry["late_seconds"], entry["rental_id"]),
    )[:10]

    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "grace_seconds": int(LATE_GRACE.total_seconds()),
        "filters": {
            "customer_code": customer,
            "depot_code": depot,
            "category_code": category,
        },
        "totals": totals,
        "buckets": buckets,
        "by_customer": by_customer[:checked_limit] if checked_limit else by_customer,
        "customer_count": len(by_customer),
        "repeat_offenders": repeat_offenders,
        "repeat_offender_count": len(repeat_offenders),
        "by_depot": _grouped(entries, "depot_code"),
        "by_category": _grouped(entries, "category_code"),
        "by_month": month_rows,
        "by_weekday": weekday_rows,
        "worst_returns": [
            {
                "rental_id": entry["rental_id"],
                "customer_code": entry["customer_code"],
                "asset_codes": entry["asset_codes"],
                "due_at": format_instant(entry["due_at"]),
                "returned_at": format_instant(entry["returned_at"]),
                "late_seconds": entry["late_seconds"],
                "late_days": entry["late_days"],
                "late_charged_cents": entry["late_charged_cents"],
                "late_expected_cents": entry["late_expected_cents"],
            }
            for entry in worst
        ],
        "still_out_overdue": _still_out_overdue(store, end),
    }


def customer_late_returns(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's row from :func:`late_return_report`, with window.

    An unknown customer is ``customer_not_found``; a known customer
    with no returns in the window gets an honest zero row.
    """
    code = require_code(customer_code, field="customer_code")
    report = late_return_report(store, starts_at, ends_at, customer_code=code)
    if report["by_customer"]:
        row = report["by_customer"][0]
    else:
        known = store.connection.execute(
            "SELECT name, contact, blocked FROM customers WHERE code = ?", (code,)
        ).fetchone()
        row = {
            "customer_code": code,
            "customer_name": str(known["name"]),
            "customer_contact": str(known["contact"]),
            "blocked": bool(known["blocked"]),
            **_summarise([]),
        }
    return {"starts_at": report["starts_at"], "ends_at": report["ends_at"], **row}


def late_return_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the per-customer ranking for CSV/table rendering."""
    if not isinstance(report, Mapping) or "by_customer" not in report:
        raise ValidationError("not a late return report", code="bad_report")
    rows = []
    for row in report["by_customer"]:
        if not isinstance(row, Mapping) or "customer_code" not in row:
            raise ValidationError("not a late return report", code="bad_report")
        rows.append(
            {
                "customer_code": row["customer_code"],
                "returned_count": row["returned_count"],
                "late_count": row["late_count"],
                "late_rate_percent": row["late_rate_percent"],
                "total_late_days": row["total_late_days"],
                "max_late_seconds": row["max_late_seconds"],
                "late_charged_cents": row["late_charged_cents"],
                "late_expected_cents": row["late_expected_cents"],
                "late_variance_cents": row["late_variance_cents"],
            }
        )
    return rows


late_returns = late_return_report

__all__ = ["customer_late_returns", "late_return_report", "late_return_rows", "late_returns"]
