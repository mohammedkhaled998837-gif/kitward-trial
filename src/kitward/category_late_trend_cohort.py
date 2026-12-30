"""Cohort loading for the category late trend report.

The returned cohort and the still-out list are read here, bucketed
per category, fleet and unattributed by UTC return month, with the
house split of late charges across reservation lines. The report
module keeps validation, trend reading and assembly.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, late_days, parse_instant

blank_month = cohort_blank_fn(
    ("set", "customers"),
    ("zero", "max_late_days returns lines late within_grace early on_time"),
    ("zero", "late_days late_seconds expected_cents charged_cents"),
)


def lines_by_rental(
    store: Store, *, returned: bool, params: tuple[str, ...]
) -> dict[int, list[dict[str, Any]]]:
    """Reservation lines for the returned cohort or the still-out list."""
    if returned:
        lines = store.fetch_all(
            "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
            "categories.code AS category_code, depots.code AS depot_code, "
            "lines.daily_rate_cents AS daily_rate_cents "
            "FROM reservation_lines AS lines "
            "JOIN assets ON assets.id = lines.asset_id "
            "JOIN categories ON categories.id = assets.category_id "
            "JOIN depots ON depots.id = assets.depot_id "
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "
            "WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?)",
            params,
        )
    else:
        lines = store.fetch_all(
            "SELECT lines.reservation_id AS reservation_id, assets.code AS asset_code, "
            "categories.code AS category_code, depots.code AS depot_code, "
            "lines.daily_rate_cents AS daily_rate_cents "
            "FROM reservation_lines AS lines "
            "JOIN assets ON assets.id = lines.asset_id "
            "JOIN categories ON categories.id = assets.category_id "
            "JOIN depots ON depots.id = assets.depot_id "
            "WHERE lines.reservation_id IN (SELECT reservation_id FROM rentals "
            "WHERE status = 'out' AND due_at < ?)",
            params,
        )
    grouped: dict[int, list[dict[str, Any]]] = {}
    for line in lines:
        grouped.setdefault(int(line["reservation_id"]), []).append(line)
    for group in grouped.values():
        group.sort(key=lambda line: (str(line["depot_code"]), str(line["asset_code"])))
    return grouped


def collect(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Per-category, fleet and unattributed return buckets by month."""
    count = len(month_index)
    window = (format_instant(starts), format_instant(ends))
    rentals = store.fetch_all(
        "SELECT rentals.id AS id, rentals.reservation_id AS reservation_id, "
        "reservations.customer_id AS customer_id, rentals.due_at AS due_at, "
        "rentals.returned_at AS returned_at, "
        "(SELECT COALESCE(SUM(charges.amount_cents), 0) FROM charges "
        "WHERE charges.rental_id = rentals.id AND charges.kind = 'late') AS charged_cents "
        "FROM rentals JOIN reservations ON reservations.id = rentals.reservation_id "
        "WHERE rentals.status = 'returned' "
        "AND rentals.returned_at >= ? AND rentals.returned_at < ? ORDER BY rentals.id",
        window,
    )
    grouped_lines = lines_by_rental(store, returned=True, params=window)
    by_category: dict[str, list[dict[str, Any]]] = {}
    fleet = [blank_month() for _ in range(count)]
    unattributed = [blank_month() for _ in range(count)]
    for row in rentals:
        all_lines = grouped_lines.get(int(row["reservation_id"]), [])
        matched = [line for line in all_lines if depot is None or line["depot_code"] == depot]
        if depot is not None and not matched:
            continue
        due = parse_instant(str(row["due_at"]))
        returned = parse_instant(str(row["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        days = late_days(due, returned, grace=LATE_GRACE)
        overrun = max(0, int((returned - due).total_seconds()))
        charged = int(row["charged_cents"])
        # House split over every line, remainder on the first; a
        # category collects only its matched lines' shares.
        share, remainder = divmod(charged, len(all_lines)) if all_lines else (0, 0)
        per_category: dict[str, list[int]] = {}
        for line in matched:
            entry = per_category.setdefault(str(line["category_code"]), [0, 0, 0])
            entry[0] += 1
            entry[1] += days * int(line["daily_rate_cents"])
            entry[2] += share + (remainder if line is all_lines[0] else 0)
        fleet_expected = sum(entry[1] for entry in per_category.values())
        fleet_charged = sum(entry[2] for entry in per_category.values())
        # (bucket, line count, expected cents, charged cents)
        targets = [(fleet[position], len(matched), fleet_expected, fleet_charged)]
        if not all_lines:
            targets[0] = (fleet[position], 0, 0, charged)
            targets.append((unattributed[position], 0, 0, charged))
        targets += [
            (
                by_category.setdefault(code, [blank_month() for _ in range(count)])[position],
                entry[0],
                entry[1],
                entry[2],
            )
            for code, entry in per_category.items()
        ]
        for bucket, line_count, expected, bucket_charged in targets:
            bucket["returns"] += 1
            bucket["lines"] += line_count
            bucket["customers"].add(int(row["customer_id"]))
            if days > 0:
                bucket["late"] += 1
            elif returned > due:
                bucket["within_grace"] += 1
            elif returned < due:
                bucket["early"] += 1
                bucket["on_time"] += 1
            else:
                bucket["on_time"] += 1
            bucket["late_days"] += days * line_count
            bucket["late_seconds"] += overrun * line_count
            bucket["max_late_days"] = max(int(bucket["max_late_days"]), days)
            bucket["expected_cents"] += expected
            bucket["charged_cents"] += bucket_charged
    return by_category, fleet, unattributed


def still_out(
    store: Store, ends: datetime, depot: str | None
) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
    """Rentals still out past due at the window end, per category and fleet."""
    rentals = store.fetch_all(
        "SELECT rentals.id AS id, rentals.reservation_id AS reservation_id, "
        "rentals.due_at AS due_at FROM rentals "
        "WHERE rentals.status = 'out' AND rentals.due_at < ? ORDER BY rentals.id",
        (format_instant(ends),),
    )
    grouped_lines = lines_by_rental(store, returned=False, params=(format_instant(ends),))
    blank = {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0}
    per_category: dict[str, dict[str, int]] = {}
    fleet = dict(blank)
    for row in rentals:
        all_lines = grouped_lines.get(int(row["reservation_id"]), [])
        matched = [line for line in all_lines if depot is None or line["depot_code"] == depot]
        if depot is not None and not matched:
            continue
        days = late_days(parse_instant(str(row["due_at"])), ends, grace=LATE_GRACE)
        codes = {str(line["category_code"]) for line in matched}
        targets = [fleet, *(per_category.setdefault(code, dict(blank)) for code in codes)]
        for entry in targets:
            entry["still_out_overdue"] += 1
            entry["still_out_billable"] += 1 if days > 0 else 0
            entry["still_out_max_days"] = max(entry["still_out_max_days"], days)
    return per_category, fleet
