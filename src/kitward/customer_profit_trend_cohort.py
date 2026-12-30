"""Cohort loading for the customer profit trend report.

Monthly buckets per customer: billed revenue by charge creation
month, write-offs by recording month, and capital wear for hire
time in each month. The report module finishes and ranks them.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

Instant = datetime | str
Segments = list[tuple[str, datetime, datetime, bool]]
Buckets = dict[int, list[dict[str, Any]]]

_ZERO_KEYS = ("gross_revenue_cents", "credits_cents", "net_revenue_cents",
              "writeoff_cents", "_hire_seconds", "charge_count", "rental_count")  # fmt: skip


def segments(start: datetime, end: datetime) -> Segments:
    """UTC month segments intersecting the half-open window."""
    result: Segments = []
    cursor = start.replace(day=1, hour=0, minute=0, second=0)
    while cursor < end:
        following = (
            cursor.replace(year=cursor.year + 1, month=1)
            if cursor.month == 12
            else cursor.replace(month=cursor.month + 1)
        )
        result.append(
            (cursor.strftime("%Y-%m"), max(cursor, start), min(following, end),
             cursor >= start and following <= end)
        )  # fmt: skip
        cursor = following
    return result


def blank_months(month_segments: Segments) -> list[dict[str, Any]]:
    return [
        {"month": month, "complete": complete, "_depreciation": Fraction(0),
         **dict.fromkeys(_ZERO_KEYS, 0)}
        for month, _start, _end, complete in month_segments
    ]  # fmt: skip


def fill_charges(
    store: Store, start_text: str, end_text: str, buckets: Buckets,
    month_index: dict[str, int],
) -> dict[int, int]:  # fmt: skip
    """Billed revenue by customer and creation month, one query."""
    rows = store.fetch_all(
        """
        SELECT res.customer_id AS customer_id, substr(ch.created_at, 1, 7) AS month,
               COUNT(DISTINCT rt.id) AS rental_count, COUNT(ch.id) AS charge_count,
               COALESCE(SUM(CASE WHEN ch.amount_cents > 0 THEN ch.amount_cents END), 0)
                   AS gross_revenue_cents,
               COALESCE(SUM(CASE WHEN ch.amount_cents < 0 THEN -ch.amount_cents END), 0)
                   AS credits_cents,
               COALESCE(SUM(ch.amount_cents), 0) AS net_revenue_cents
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations res ON res.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        GROUP BY res.customer_id, month
        """,
        (start_text, end_text),
    )
    keys = ("gross_revenue_cents", "credits_cents", "net_revenue_cents",
            "charge_count", "rental_count")  # fmt: skip
    for row in rows:
        bucket = buckets[int(row["customer_id"])][month_index[str(row["month"])]]
        for key in keys:
            bucket[key] = int(row[key])
    rental_rows = store.fetch_all(
        """
        SELECT res.customer_id AS customer_id, COUNT(DISTINCT rt.id) AS rental_count
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        JOIN reservations res ON res.id = rt.reservation_id
        WHERE ch.created_at >= ? AND ch.created_at < ?
        GROUP BY res.customer_id
        """,
        (start_text, end_text),
    )
    return {int(row["customer_id"]): int(row["rental_count"]) for row in rental_rows}


def fill_writeoffs(
    store: Store, start_text: str, end_text: str, buckets: Buckets,
    month_index: dict[str, int],
) -> None:  # fmt: skip
    """Bad debt by the customer it was written off against, by month."""
    rows = store.fetch_all(
        """
        SELECT customer_id, substr(created_at, 1, 7) AS month,
               COALESCE(SUM(amount_cents), 0) AS writeoff_cents
        FROM payments
        WHERE kind = 'writeoff' AND created_at >= ? AND created_at < ?
        GROUP BY customer_id, month
        """,
        (start_text, end_text),
    )
    for row in rows:
        bucket = buckets[int(row["customer_id"])][month_index[str(row["month"])]]
        bucket["writeoff_cents"] = int(row["writeoff_cents"])


def fill_depreciation(
    store: Store, month_segments: Segments, life_years: int, buckets: Buckets
) -> dict[int, int]:
    """Capital wear for hire time in each month; provisional counts."""
    start, end = month_segments[0][1], month_segments[-1][2]
    rows = store.fetch_all(
        """
        SELECT res.customer_id AS customer_id, rt.checked_out_at,
               rt.due_at, rt.returned_at,
               COALESCE(SUM(a.replacement_cents), 0) AS replacement_cents
        FROM rentals rt
        JOIN reservations res ON res.id = rt.reservation_id
        LEFT JOIN reservation_lines line ON line.reservation_id = res.id
        LEFT JOIN assets a ON a.id = line.asset_id
        WHERE rt.checked_out_at < ?
          AND COALESCE(rt.returned_at, rt.due_at) > ?
        GROUP BY rt.id, res.customer_id, rt.checked_out_at, rt.due_at,
                 rt.returned_at
        """,
        (format_instant(end), format_instant(start)),
    )
    provisional: dict[int, int] = {}
    life_seconds = life_years * 365 * 86400
    for row in rows:
        customer_id = int(row["customer_id"])
        hire_start = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        hire_end = parse_instant(str(row["returned_at"] or row["due_at"]), field="returned_at")
        if row["returned_at"] is None:
            provisional[customer_id] = provisional.get(customer_id, 0) + 1
        replacement = int(row["replacement_cents"])
        for index, (_month, seg_start, seg_end, _complete) in enumerate(month_segments):
            overlap = (min(hire_end, seg_end) - max(hire_start, seg_start)).total_seconds()
            seconds = int(overlap)
            if seconds <= 0:
                continue
            bucket = buckets[customer_id][index]
            bucket["_hire_seconds"] = int(bucket["_hire_seconds"]) + seconds
            bucket["_depreciation"] = bucket["_depreciation"] + Fraction(
                replacement * seconds, life_seconds
            )
    return provisional
