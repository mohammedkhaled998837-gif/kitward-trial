"""Cohort loading for the asset cancellation trend.

The register scope (depot/category filters and the assets inside
them) and the per-asset-month cohort figures live here; the report
module reads the trend off them. Every reservation created in the
half-open window counts once per asset line, whatever its status, so
lost (cancelled plus expired) over all bookings has an honest
denominator. Lost quoted cents split evenly across lines, remainder
on the first by asset code, the house split rule. Released seconds
are the full hire length of lost bookings, per line. Notice comes
from the earliest ``reservation.cancelled`` audit row: hire start
less that instant, negative after the start; no audit row is
``unknown_notice``, never an invented instant, and expired bookings
are not judged for notice. Short notice is under forty-eight hours.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_month as _cohort_month
from kitward.trend_support import grouped_cohort_head as _grouped_cohort_head
from kitward.trend_support import grouped_rows as _grouped_rows

STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")
LOST = ("cancelled", "expired")
SHORT_NOTICE_SECONDS = 48 * 3600


blank_month = _blank_month_fn(
    (
        *STATUSES,
        "bookings released_seconds quoted_lost_cents notice_seconds "
        "notice_known short_notice unknown_notice",
    ),
    set_keys=("customers",),
)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Cohort figures per asset-month, by reservation creation month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, reservations.customer_id AS customer_id, "
        "reservations.status AS status, reservations.starts_at AS starts_at, "
        "reservations.ends_at AS ends_at, reservations.created_at AS created_at, "
        "reservations.quoted_cents AS quoted_cents, assets.code AS asset_code, "
        "(SELECT MIN(audit.created_at) FROM audit_log AS audit "
        "WHERE audit.entity = 'reservation' AND audit.entity_id = reservations.id "
        "AND audit.action = 'reservation.cancelled') AS cancelled_at "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "WHERE reservations.created_at >= ? AND reservations.created_at < ? "
        "ORDER BY reservations.id, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    # Group lines per reservation first: the quoted split needs every
    # line, not only the lines that survive the depot/category scope.
    grouped = _grouped_rows(rows, "reservation_id")
    count = len(month_index)
    per_asset: dict[str, list[dict[str, Any]]] = {}
    for lines in grouped.values():
        first, _, position, share, remainder = _grouped_cohort_head(
            lines, month_index, "created_at", "quoted_cents"
        )
        status = str(first["status"])
        hire_start = parse_instant(str(first["starts_at"]))
        hire_end = parse_instant(str(first["ends_at"]))
        for offset, row in enumerate(lines):
            month = _cohort_month(per_asset, row, count, blank_month, position)
            month["bookings"] += 1
            month[status] += 1
            month["customers"].add(int(row["customer_id"]))
            if status in LOST:
                month["released_seconds"] += int((hire_end - hire_start).total_seconds())
                month["quoted_lost_cents"] += share + (remainder if offset == 0 else 0)
            if status == "cancelled":
                if row["cancelled_at"] is None:
                    month["unknown_notice"] += 1
                else:
                    notice = int(
                        (hire_start - parse_instant(str(row["cancelled_at"]))).total_seconds()
                    )
                    month["notice_seconds"] += notice
                    month["notice_known"] += 1
                    if notice < SHORT_NOTICE_SECONDS:
                        month["short_notice"] += 1
    return per_asset
