"""Cohort loading for the category cancellation trend report."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")
LOST = ("cancelled", "expired")
SHORT_NOTICE_SECONDS = 48 * 3600


blank_month = cohort_blank_fn(
    ("zero", STATUSES),
    ("zero", "bookings lines released_seconds quoted_lost_cents notice_seconds"),
    ("zero", "notice_known short_notice unknown_notice"),
    ("set", "customers"),
)


def collect(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Per-category, fleet and unattributed cohort buckets by month."""
    count = len(month_index)
    reservations = store.fetch_all(
        "SELECT reservations.id AS id, reservations.customer_id AS customer_id, "
        "reservations.starts_at AS starts_at, reservations.ends_at AS ends_at, "
        "reservations.status AS status, reservations.quoted_cents AS quoted_cents, "
        "reservations.created_at AS created_at, "
        "(SELECT MIN(audit.created_at) FROM audit_log AS audit "
        "WHERE audit.entity = 'reservation' AND audit.entity_id = reservations.id "
        "AND audit.action = 'reservation.cancelled') AS cancelled_at "
        "FROM reservations WHERE reservations.created_at >= ? "
        "AND reservations.created_at < ? ORDER BY reservations.id",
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
        hire_start = parse_instant(str(row["starts_at"]))
        duration = int((parse_instant(str(row["ends_at"])) - hire_start).total_seconds())
        # House split: even shares, remainder on the first line.
        share, remainder = divmod(int(row["quoted_cents"]), len(all_lines)) if all_lines else (0, 0)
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
        notice: int | None = None
        if status == "cancelled" and row["cancelled_at"] is not None:
            notice = int((hire_start - parse_instant(str(row["cancelled_at"]))).total_seconds())
        # (bucket, lost quoted share, line count)
        targets = [(fleet[position], int(row["quoted_cents"]), len(matched))]
        if not all_lines:
            targets.append((unattributed[position], int(row["quoted_cents"]), 0))
        targets += [
            (
                by_category.setdefault(code, [blank_month() for _ in range(count)])[position],
                cents,
                line_counts[code],
            )
            for code, cents in shares.items()
        ]
        for bucket, cents, line_count in targets:
            bucket["bookings"] += 1
            bucket["lines"] += line_count
            bucket[status] += 1
            bucket["customers"].add(int(row["customer_id"]))
            if status in LOST:
                bucket["released_seconds"] += duration * line_count
                bucket["quoted_lost_cents"] += cents
            if status == "cancelled":
                if notice is None:
                    bucket["unknown_notice"] += 1
                else:
                    bucket["notice_seconds"] += notice
                    bucket["notice_known"] += 1
                    if notice < SHORT_NOTICE_SECONDS:
                        bucket["short_notice"] += 1
    return by_category, fleet, unattributed
