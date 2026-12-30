"""Cohort loading for the category booking trend report.

Reservations created in the window are bucketed by creation month
into per-category, fleet and unattributed month buckets; quoted
cents follow the house split rule (even shares across lines,
remainder on the first line by depot then asset code), and the
converted/draft/lost quoted partition is kept per category.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")

blank_month = cohort_blank_fn(
    ("zero", "bookings lines quoted_cents converted_quoted_cents draft_quoted_cents"),
    ("zero", "lost_quoted_cents lead_seconds duration_seconds"),
    ("set", "customers"),
    ("counts", "statuses", STATUSES),
)


def collect(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Per-category, fleet and unattributed booking buckets by month."""
    count = len(month_index)
    reservations = store.fetch_all(
        "SELECT id, customer_id, starts_at, ends_at, status, quoted_cents, created_at "
        "FROM reservations WHERE created_at >= ? AND created_at < ? ORDER BY id",
        (format_instant(starts), format_instant(ends)),
    )
    lines = store.fetch_all(
        "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
        "categories.code AS category_code, depots.code AS depot_code "
        "FROM reservation_lines AS lines "
        "JOIN assets ON assets.id = lines.asset_id "
        "JOIN categories ON categories.id = assets.category_id "
        "JOIN depots ON depots.id = assets.depot_id "
        "WHERE lines.reservation_id IN "
        "(SELECT id FROM reservations WHERE created_at >= ? AND created_at < ?)",
        (format_instant(starts), format_instant(ends)),
    )
    lines_by_reservation: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        lines_by_reservation.setdefault(int(line["reservation_id"]), []).append(line)
    by_category: dict[str, list[dict[str, Any]]] = {}
    fleet = [blank_month() for _ in range(count)]
    unattributed = [blank_month() for _ in range(count)]
    for row in reservations:
        created = parse_instant(str(row["created_at"]))
        position = month_index[(created.year, created.month)]
        all_lines = sorted(
            lines_by_reservation.get(int(row["id"]), []),
            key=lambda line: (str(line["depot_code"]), str(line["asset_code"])),
        )
        matched = [line for line in all_lines if depot is None or line["depot_code"] == depot]
        if depot is not None and not matched:
            continue
        status = str(row["status"])
        quoted = int(row["quoted_cents"])
        lead = int((parse_instant(str(row["starts_at"])) - created).total_seconds())
        duration = int(
            (
                parse_instant(str(row["ends_at"])) - parse_instant(str(row["starts_at"]))
            ).total_seconds()
        )
        # House split: even shares, remainder on the first line.
        share, remainder = divmod(quoted, len(all_lines)) if all_lines else (0, 0)
        shares: dict[str, int] = {}
        line_counts: dict[str, int] = {}
        for index, line in enumerate(matched):
            code = str(line["category_code"])
            shares[code] = (
                shares.get(code, 0)
                + share
                + (remainder if index == 0 and matched[0] is all_lines[0] else 0)
            )
            line_counts[code] = line_counts.get(code, 0) + 1
        # (bucket, quoted share, line count, partition quoted by status)
        targets = [(fleet[position], quoted, len(matched), False)]
        if not all_lines:
            targets.append((unattributed[position], quoted, 0, False))
        targets += [
            (
                by_category.setdefault(code, [blank_month() for _ in range(count)])[position],
                cents,
                line_counts[code],
                True,
            )
            for code, cents in shares.items()
        ]
        for bucket, cents, line_count, partition in targets:
            bucket["bookings"] += 1
            bucket["lines"] += line_count
            bucket["customers"].add(int(row["customer_id"]))
            bucket["statuses"][status] += 1
            bucket["quoted_cents"] += cents
            bucket["lead_seconds"] += lead
            bucket["duration_seconds"] += duration
            if partition:
                key = (
                    "converted_quoted_cents"
                    if status in ("confirmed", "fulfilled")
                    else "draft_quoted_cents"
                    if status == "draft"
                    else "lost_quoted_cents"
                )
                bucket[key] += cents
    return by_category, fleet, unattributed
