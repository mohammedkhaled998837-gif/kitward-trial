"""Booking lead time: how far ahead hires are made, and what cancels.

The report is read-only and selects reservations by the instant they
were created, in a half-open window ``[starts_at, ends_at)`` on
``reservations.created_at``. That is the booking cohort an operator
can act on: every reservation created in the window is counted once,
whatever its current status, and reservations created outside it are
not pulled in merely because the hire itself starts inside it.

Lead time is exact whole seconds from creation to the hire start,
``reservation.starts_at - reservation.created_at``. It can be
negative: a walk-in recorded after the hire nominally started, or a
backdated entry. Negative leads are counted in their own bucket and
kept in the statistics rather than clamped to zero, because clamping
would flatter the average and hide the recording practice.

Two different "last minute" figures are reported, because they answer
different questions and are often confused:

- ``same_day`` compares UTC calendar dates: the reservation was
  created on the same UTC date the hire starts. A booking made at
  23:00 for 01:00 the next morning is not same-day, however short
  the lead; a booking made at 00:30 for 23:30 that evening is.
- ``within_24h`` is a duration: ``0 <= lead < 24 hours``. Negative
  leads are not within-24h bookings; they are reported separately.

Cancellation rate is cancelled reservations as a share of the whole
created cohort. It is also broken down by lead bucket and by
customer, because a single rate hides whether cancellations cluster
in last-minute or far-ahead bookings. Percentages are two decimals,
half-up, and ``None`` when the denominator is zero: a rate over no
bookings is not zero percent, it is unknown.

Two audit-derived views sit beside the cohort figures. Confirmed
lead time measures hire start less the earliest
``reservation.confirmed`` audit instant, for reservations that have
one; confirmed or fulfilled reservations without that audit row
(only possible through direct database writes or imported history)
are counted as missing rather than assumed confirmed at creation.
Cancellation notice measures hire start less the earliest
``reservation.cancelled`` audit instant for cancelled reservations,
so a cancellation after the hire was due to start has negative
notice. The audit detail also records whether the reservation was a
draft or confirmed when cancelled; anything else is ``unknown``.
Neither view changes the cohort counts: status on the reservation
row is authoritative for what the booking is now.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.booking_lead_time_cohort import load as _load_cohort
from kitward.booking_lead_time_support import BUCKETS as _BUCKETS
from kitward.booking_lead_time_support import DAY as _DAY
from kitward.booking_lead_time_support import MAX_LIMIT as _MAX_LIMIT
from kitward.booking_lead_time_support import Instant
from kitward.booking_lead_time_support import moment as _moment
from kitward.booking_lead_time_support import percent as _percent
from kitward.booking_lead_time_support import stats as _stats
from kitward.bookings import RESERVATION_STATUSES
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code, require_int

__all__ = [
    "Instant",
    "booking_lead_time",
    "lead_time_rows",
]


def booking_lead_time(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Lead-time analysis for reservations created in the window.

    Instants may be aware datetimes or ISO-8601 text with an offset;
    fractional seconds are refused rather than truncated across a
    boundary. With ``customer_code`` the cohort is that customer's
    reservations only (an unknown code is ``customer_not_found``,
    never an empty report). ``limit`` caps the individual
    reservation entries returned; every total, bucket and breakdown
    still describes the whole cohort. Read-only.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    checked_limit = (
        None if limit is None else require_int(limit, field="limit", minimum=1, maximum=_MAX_LIMIT)
    )
    wanted = None if customer_code is None else require_code(customer_code, field="customer_code")
    if wanted is not None:
        row = store.fetch_one("SELECT code FROM customers WHERE code = ?", (wanted,))
        if row is None:
            raise NotFoundError(f"customer {wanted!r} does not exist", code="customer_not_found")
    start_text, end_text = format_instant(start), format_instant(end)

    entries = _load_cohort(store, start_text, end_text, wanted)

    count = len(entries)
    cancelled_entries = [entry for entry in entries if entry["status"] == "cancelled"]
    same_day_count = sum(1 for entry in entries if entry["same_day"])
    within_24h_count = sum(1 for entry in entries if entry["within_24h"])

    totals = {
        "reservation_count": count,
        "cancelled_count": len(cancelled_entries),
        "cancellation_rate_percent": _percent(len(cancelled_entries), count),
        "same_day_count": same_day_count,
        "same_day_share_percent": _percent(same_day_count, count),
        "within_24h_count": within_24h_count,
        "within_24h_share_percent": _percent(within_24h_count, count),
        "negative_lead_count": sum(1 for entry in entries if entry["lead_seconds"] < 0),
        "at_least_7_days_count": sum(1 for entry in entries if entry["lead_seconds"] >= 7 * _DAY),
        "at_least_30_days_count": sum(1 for entry in entries if entry["lead_seconds"] >= 30 * _DAY),
        "quoted_cents": sum(int(entry["quoted_cents"]) for entry in entries),
        "cancelled_quoted_cents": sum(int(entry["quoted_cents"]) for entry in cancelled_entries),
        "same_day_quoted_cents": sum(
            int(entry["quoted_cents"]) for entry in entries if entry["same_day"]
        ),
        "asset_line_count": sum(int(entry["asset_count"]) for entry in entries),
    }

    by_status: dict[str, dict[str, Any]] = {}
    for status in RESERVATION_STATUSES:
        group = [entry for entry in entries if entry["status"] == status]
        group_same_day = sum(1 for entry in group if entry["same_day"])
        by_status[status] = {
            "count": len(group),
            "share_percent": _percent(len(group), count),
            "same_day_count": group_same_day,
            "same_day_share_percent": _percent(group_same_day, len(group)),
            "quoted_cents": sum(int(entry["quoted_cents"]) for entry in group),
            "lead": _stats([int(entry["lead_seconds"]) for entry in group]),
        }

    buckets: list[dict[str, Any]] = []
    for name, minimum, maximum in _BUCKETS:
        group = [entry for entry in entries if entry["bucket"] == name]
        group_cancelled = sum(1 for entry in group if entry["status"] == "cancelled")
        group_same_day = sum(1 for entry in group if entry["same_day"])
        buckets.append(
            {
                "bucket": name,
                "min_lead_seconds": minimum,
                "max_lead_seconds_exclusive": maximum,
                "count": len(group),
                "share_percent": _percent(len(group), count),
                "cancelled_count": group_cancelled,
                "cancellation_rate_percent": _percent(group_cancelled, len(group)),
                "same_day_count": group_same_day,
                "quoted_cents": sum(int(entry["quoted_cents"]) for entry in group),
            }
        )

    by_customer: list[dict[str, Any]] = []
    for code in sorted({str(entry["customer_code"]) for entry in entries}):
        group = [entry for entry in entries if entry["customer_code"] == code]
        group_cancelled = sum(1 for entry in group if entry["status"] == "cancelled")
        group_same_day = sum(1 for entry in group if entry["same_day"])
        by_customer.append(
            {
                "customer_code": code,
                "customer_name": group[0]["customer_name"],
                "blocked": group[0]["blocked"],
                "reservation_count": len(group),
                "cancelled_count": group_cancelled,
                "cancellation_rate_percent": _percent(group_cancelled, len(group)),
                "same_day_count": group_same_day,
                "same_day_share_percent": _percent(group_same_day, len(group)),
                "quoted_cents": sum(int(entry["quoted_cents"]) for entry in group),
                "lead": _stats([int(entry["lead_seconds"]) for entry in group]),
            }
        )
    by_customer.sort(key=lambda row: (-int(row["reservation_count"]), str(row["customer_code"])))

    confirmed_leads = [
        int(entry["confirmed_lead_seconds"])
        for entry in entries
        if entry["confirmed_lead_seconds"] is not None
    ]
    confirmed_view = {
        "with_audit_count": len(confirmed_leads),
        # Confirmed or fulfilled now, but no confirmation audit row:
        # the confirmed lead cannot be known and is not invented.
        "missing_audit_count": sum(
            1
            for entry in entries
            if entry["status"] in ("confirmed", "fulfilled")
            and entry["confirmed_lead_seconds"] is None
        ),
        "lead": _stats(confirmed_leads),
    }

    notices = [
        int(entry["cancellation_notice_seconds"])
        for entry in cancelled_entries
        if entry["cancellation_notice_seconds"] is not None
    ]
    cancelled_from = {"draft": 0, "confirmed": 0, "unknown": 0}
    for entry in cancelled_entries:
        detail = entry["_cancelled_detail"]
        if detail == "was draft":
            cancelled_from["draft"] += 1
        elif detail == "was confirmed":
            cancelled_from["confirmed"] += 1
        else:
            cancelled_from["unknown"] += 1
    cancellation_view = {
        "with_audit_count": len(notices),
        "missing_audit_count": len(cancelled_entries) - len(notices),
        "cancelled_from": cancelled_from,
        "after_start_count": sum(1 for notice in notices if notice < 0),
        "within_24h_of_start_count": sum(1 for notice in notices if 0 <= notice < _DAY),
        "notice": _stats(notices),
    }

    for entry in entries:
        del entry["_cancelled_detail"]
    selected = entries
    truncated = False
    if checked_limit is not None and len(selected) > checked_limit:
        selected = selected[:checked_limit]
        truncated = True
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "customer_code": wanted,
        "reservations": selected,
        "reservation_count": len(selected),
        "truncated": truncated,
        "totals": totals,
        "lead": _stats([int(entry["lead_seconds"]) for entry in entries]),
        "by_status": by_status,
        "buckets": buckets,
        "by_customer": by_customer,
        "confirmed": confirmed_view,
        "cancellation": cancellation_view,
    }


def lead_time_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a lead-time report to one row per lead bucket.

    Refuses mappings that did not come from :func:`booking_lead_time`,
    so a hand-built dict cannot be rendered as if it were measured.
    """
    buckets = report.get("buckets") if isinstance(report, Mapping) else None
    if not isinstance(buckets, list) or not all(
        isinstance(row, Mapping) and "bucket" in row and "count" in row for row in buckets
    ):
        raise ValidationError("report did not come from booking_lead_time", code="bad_report")
    return [dict(row) for row in buckets]
