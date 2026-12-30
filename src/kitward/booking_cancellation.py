"""Booking cancellations: rate, notice, released time and value at risk.

Read-only. The cohort is reservations created in the half-open
window ``[starts_at, ends_at)``, whatever their current status, so
cancellation rate has an honest denominator. A booking created
before the window is not pulled in because it cancelled inside it;
one created inside remains even if cancellation falls after it.

Timing comes from the earliest ``reservation.cancelled`` audit row:
notice is hire start less that instant (negative after the start),
age is that instant less creation, and the detail says whether it
was draft or confirmed. Missing audit rows are counted in
``unknown_notice``, never assigned an invented instant; a
cancellation audit on a non-cancelled row is inconsistent, never
an override. Money is exact snapshotted cents. Released asset-time
is hire duration times line count. Depot/category attribution uses
the first line by depot then asset code, so groupings reconcile;
no lines is ``unattributed``. Percentages/means are half-up 2dp,
``None`` over zero; even medians can end in ``.5``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.booking_cancellation_cohort import DAY as _DAY
from kitward.booking_cancellation_cohort import LEAD_BUCKETS as _LEAD_BUCKETS
from kitward.booking_cancellation_cohort import NOTICE_BUCKETS as _NOTICE_BUCKETS
from kitward.booking_cancellation_cohort import bucket_name as _bucket_name
from kitward.booking_cancellation_cohort import cohort as _cohort
from kitward.booking_cancellation_support import WEEKDAYS as _WEEKDAYS
from kitward.booking_cancellation_support import cancelled_slice as _cancelled_slice
from kitward.booking_cancellation_support import checked_limit as _checked_limit
from kitward.booking_cancellation_support import count as _count
from kitward.booking_cancellation_support import grouped as _grouped
from kitward.booking_cancellation_support import moment as _moment
from kitward.booking_cancellation_support import public as _public
from kitward.booking_cancellation_support import stats as _stats
from kitward.booking_cancellation_support import summarise as _summarise
from kitward.booking_cancellation_support import values as _values
from kitward.bookings import RESERVATION_STATUSES
from kitward.errors import ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import known_code as _known_code
from kitward.validation import require_code

Instant = datetime | str


def cancellation_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only cancellation analytics for bookings created in window.

    Filters narrow the cohort: ``customer_code`` to one customer,
    ``depot_code``/``category_code`` to bookings whose first line
    sits at that depot or in that category. ``limit`` caps the
    individual ``cancellations`` list only; totals and every
    grouping always cover the whole filtered cohort. Unknown filter
    codes are typed not-found errors, never an empty report.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    checked_limit = _checked_limit(limit)
    customer = _known_code(store, "customers", customer_code, field="customer")
    depot = _known_code(store, "depots", depot_code, field="depot")
    category = _known_code(store, "categories", category_code, field="category")

    entries = _cohort(store, start, end)
    wanted_by_key = dict(customer_code=customer, depot_code=depot, category_code=category)
    for key, wanted in wanted_by_key.items():
        if wanted is not None:
            entries = [entry for entry in entries if entry[key] == wanted]
    cancelled = [entry for entry in entries if entry["cancelled"]]
    notices = _values(cancelled, "notice_seconds")

    totals = _summarise(entries)
    totals.update(asset_line_count=sum(x["asset_count"] for x in entries))
    totals.update(unattributed_count=_count(entries, "depot_code", None))
    totals.update(cancelled_from_draft_count=_count(cancelled, "cancelled_from", "draft"))
    totals["cancelled_from_confirmed_count"] = _count(cancelled, "cancelled_from", "confirmed")
    totals.update(cancelled_from_unknown_count=_count(cancelled, "cancelled_from", "unknown"))
    totals["missing_cancellation_audit_count"] = _count(cancelled, "has_cancellation_audit", False)
    totals["inconsistent_cancellation_audit_count"] = sum(
        1 for x in entries if x["has_cancellation_audit"] and not x["cancelled"]
    )
    totals.update(after_start_count=sum(1 for notice in notices if notice < 0))
    totals.update(within_24h_notice_count=sum(1 for n in notices if 0 <= n < _DAY))
    totals.update(lead=_stats([x["lead_seconds"] for x in cancelled]))
    totals.update(age_at_cancellation=_stats(_values(cancelled, "age_at_cancellation_seconds")))
    totals["confirmed_age_at_cancellation"] = _stats(
        _values(cancelled, "confirmed_age_at_cancellation_seconds")
    )

    notice_buckets = []
    for name, minimum, maximum in (*_NOTICE_BUCKETS, ("unknown_notice", None, None)):
        members = [x for x in cancelled if x["notice_bucket"] == name]
        bucket: dict[str, Any] = dict(min_notice_seconds=minimum)
        bucket.update(max_notice_seconds_exclusive=maximum)
        bucket.update(_cancelled_slice("bucket", name, members, len(cancelled)))
        notice_buckets.append(bucket)
    lead_buckets = []
    for name, minimum, maximum in _LEAD_BUCKETS:
        members = [x for x in entries if _bucket_name(x["lead_seconds"], _LEAD_BUCKETS) == name]
        bucket = dict(bucket=name, min_lead_seconds=minimum)
        bucket.update(max_lead_seconds_exclusive=maximum, **_summarise(members))
        lead_buckets.append(bucket)

    by_customer = []
    customers: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        customers.setdefault(entry["customer_code"], []).append(entry)
    for code, members in customers.items():
        row = dict(customer_code=code, customer_name=members[0]["customer_name"])
        row.update(customer_contact=members[0]["customer_contact"])
        row.update(blocked=members[0]["blocked"], **_summarise(members))
        by_customer.append(row)
    by_customer.sort(
        key=lambda r: (-r["cancelled_count"], -r["cancelled_quoted_cents"], r["customer_code"])
    )
    repeat_keys = ["customer_code", "cancelled_count", "reservation_count"]
    repeat_keys += ["cancellation_rate_percent", "cancelled_quoted_cents"]
    repeat_cancellers = [
        {key: row[key] for key in repeat_keys} for row in by_customer if row["cancelled_count"] >= 2
    ]

    month_groups: dict[str, list[dict[str, Any]]] = {}
    for entry in cancelled:
        label = entry["cancelled_at"].strftime("%Y-%m") if entry["cancelled_at"] else "unknown"
        month_groups.setdefault(label, []).append(entry)
    by_month = [
        _cancelled_slice("month", label, month_groups[label], len(cancelled))
        for label in sorted(month_groups, key=lambda value: (value == "unknown", value))
    ]
    by_weekday = []
    for index, name in enumerate(_WEEKDAYS):
        members = [
            x
            for x in cancelled
            if x["cancelled_at"] is not None and x["cancelled_at"].weekday() == index
        ]
        by_weekday.append(_cancelled_slice("weekday", name, members, len(cancelled)))

    ordered = sorted(
        cancelled,
        key=lambda x: (
            x["cancelled_at"] is None,
            x["cancelled_at"] or x["created_at"],
            x["reservation_id"],
        ),
    )
    selected = ordered[:checked_limit] if checked_limit else ordered
    shortest = sorted(
        (x for x in cancelled if x["notice_seconds"] is not None),
        key=lambda x: (x["notice_seconds"], x["reservation_id"]),
    )[:10]
    report: dict[str, Any] = dict(starts_at=format_instant(start), ends_at=format_instant(end))
    report.update(filters=dict(customer_code=customer, depot_code=depot))
    report["filters"].update(category_code=category)
    report.update(totals=totals, notice_buckets=notice_buckets, lead_buckets=lead_buckets)
    report["by_status"] = {
        status: _summarise([x for x in entries if x["status"] == status])
        for status in RESERVATION_STATUSES
    }
    report.update(by_customer=by_customer, customer_count=len(by_customer))
    report.update(repeat_cancellers=repeat_cancellers)
    report.update(repeat_canceller_count=len(repeat_cancellers))
    report.update(by_depot=_grouped(entries, "depot_code"))
    report.update(by_category=_grouped(entries, "category_code"))
    report.update(by_cancellation_month=by_month, by_cancellation_weekday=by_weekday)
    report.update(cancellations=[_public(x) for x in selected])
    report.update(cancellation_count=len(selected), truncated=len(selected) < len(cancelled))
    report.update(shortest_notice=[_public(x) for x in shortest])
    return report


def customer_cancellations(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's row; unknown is refused, quiet gets a zero row."""
    code = require_code(customer_code, field="customer_code")
    report = cancellation_report(store, starts_at, ends_at, customer_code=code)
    if report["by_customer"]:
        row = report["by_customer"][0]
    else:
        known = store.fetch_one(
            "SELECT name, contact, blocked FROM customers WHERE code = ?", (code,)
        )
        assert known is not None  # cancellation_report already refused unknown codes
        row = dict(customer_code=code, customer_name=str(known["name"]))
        row.update(customer_contact=str(known["contact"]), blocked=bool(known["blocked"]))
        row.update(_summarise([]))
    return {"starts_at": report["starts_at"], "ends_at": report["ends_at"], **row}


def cancellation_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the per-customer ranking for CSV/table rendering."""
    if not isinstance(report, Mapping) or "by_customer" not in report:
        raise ValidationError("not a booking cancellation report", code="bad_report")
    keys = ["customer_code", "reservation_count", "cancelled_count"]
    keys += ["cancellation_rate_percent", "quoted_cents", "cancelled_quoted_cents"]
    keys += ["cancelled_quoted_share_percent", "cancelled_deposit_cents"]
    keys += ["released_asset_seconds", "released_asset_days"]
    rows = []
    for row in report["by_customer"]:
        if not isinstance(row, Mapping) or "customer_code" not in row:
            raise ValidationError("not a booking cancellation report", code="bad_report")
        flat = {key: row[key] for key in keys}
        flat.update(mean_notice_seconds=row["notice"]["mean_seconds"])
        flat.update(median_notice_seconds=row["notice"]["median_seconds"])
        rows.append(flat)
    return rows


booking_cancellation_report = cancellation_report
__all__ = ["_cohort", "booking_cancellation_report", "cancellation_report"]
__all__ += ["cancellation_rows", "customer_cancellations"]
