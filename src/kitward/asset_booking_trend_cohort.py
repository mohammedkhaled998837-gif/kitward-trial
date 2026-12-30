"""Asset booking trend cohort: booking figures per asset-month.

The loading layer behind :mod:`kitward.asset_booking_trend`: every
reservation created in the half-open window counts once per asset on its
lines, in the UTC month the reservation was created, whatever its current
status. Booked seconds, quoted cents and lead time cover confirmed and
fulfilled bookings only; quoted cents split evenly across a reservation's
lines, remainder on the first line by asset code, the house split rule.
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
FIRM = ("confirmed", "fulfilled")


blank_month = _blank_month_fn(
    (*STATUSES, "bookings booked_seconds quoted_cents lead_seconds"), set_keys=("customers",)
)


def bookings(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Booking cohort figures per asset-month, by creation month."""
    rows = store.fetch_all(
        "SELECT reservations.id AS reservation_id, reservations.customer_id AS customer_id, "
        "reservations.status AS status, reservations.starts_at AS starts_at, "
        "reservations.ends_at AS ends_at, reservations.created_at AS created_at, "
        "reservations.quoted_cents AS quoted_cents, assets.code AS asset_code "
        "FROM reservation_lines AS lines "
        "JOIN reservations ON reservations.id = lines.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "WHERE reservations.created_at >= ? AND reservations.created_at < ? "
        "ORDER BY reservations.id, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    # Group lines first: the quoted split needs every line of a booking.
    grouped = _grouped_rows(rows, "reservation_id")
    count = len(month_index)
    per_asset: dict[str, list[dict[str, Any]]] = {}
    for lines in grouped.values():
        first, created, position, share, remainder = _grouped_cohort_head(
            lines, month_index, "created_at", "quoted_cents"
        )
        status = str(first["status"])
        for offset, row in enumerate(lines):
            month = _cohort_month(per_asset, row, count, blank_month, position)
            month["bookings"] += 1
            month[status] += 1
            month["customers"].add(int(row["customer_id"]))
            if status in FIRM:
                hire_start = parse_instant(str(row["starts_at"]))
                hire_end = parse_instant(str(row["ends_at"]))
                month["booked_seconds"] += int((hire_end - hire_start).total_seconds())
                month["quoted_cents"] += share + (remainder if offset == 0 else 0)
                month["lead_seconds"] += int((hire_start - created).total_seconds())
    return per_asset
