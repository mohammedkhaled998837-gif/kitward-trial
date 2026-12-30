"""Asset late trend cohort: returned and still-out loading per asset.

The loading layer behind the asset late trend report: blank month
buckets, the returned-rental cohort figures per asset-month (house
split of late charges across every line, remainder on the first by
asset code), and the rentals still out past due at the window end,
counted beside the trend and never in the rate.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.rentals import LATE_GRACE
from kitward.store import Store
from kitward.timeparse import format_instant, late_days, parse_instant
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_month as _cohort_month
from kitward.trend_support import grouped_cohort_head as _grouped_cohort_head
from kitward.trend_support import grouped_rows as _grouped_rows

blank_month = _blank_month_fn(
    (
        "max_late_days returns late within_grace early on_time "
        "late_days late_seconds expected_cents charged_cents",
    ),
    set_keys=("customers",),
)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
) -> dict[str, list[dict[str, Any]]]:
    """Returned-rental figures per asset-month, by return month."""
    rows = store.fetch_all(
        "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "
        "rentals.due_at AS due_at, rentals.returned_at AS returned_at, "
        "lines.daily_rate_cents AS daily_rate_cents, assets.code AS asset_code, "
        "(SELECT COALESCE(SUM(charges.amount_cents), 0) FROM charges "
        "WHERE charges.rental_id = rentals.id AND charges.kind = 'late') AS charged_cents "
        "FROM rentals "
        "JOIN reservations ON reservations.id = rentals.reservation_id "
        "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "WHERE rentals.status = 'returned' "
        "AND rentals.returned_at >= ? AND rentals.returned_at < ? "
        "ORDER BY rentals.id, assets.code",
        (format_instant(starts), format_instant(ends)),
    )
    # Group lines per rental first: the charged split needs every
    # line, not only the lines that survive the depot/category scope.
    grouped = _grouped_rows(rows, "rental_id")
    count = len(month_index)
    per_asset: dict[str, list[dict[str, Any]]] = {}
    for lines in grouped.values():
        due = parse_instant(str(lines[0]["due_at"]))
        _, returned, position, share, remainder = _grouped_cohort_head(
            lines, month_index, "returned_at", "charged_cents"
        )
        days = late_days(due, returned, grace=LATE_GRACE)
        overrun = max(0, int((returned - due).total_seconds()))
        for offset, row in enumerate(lines):
            month = _cohort_month(per_asset, row, count, blank_month, position)
            month["returns"] += 1
            month["customers"].add(int(row["customer_id"]))
            if days > 0:
                month["late"] += 1
            elif returned > due:
                month["within_grace"] += 1
            elif returned < due:
                month["early"] += 1
                month["on_time"] += 1
            else:
                month["on_time"] += 1
            month["late_days"] += days
            month["late_seconds"] += overrun
            month["max_late_days"] = max(int(month["max_late_days"]), days)
            month["expected_cents"] += days * int(row["daily_rate_cents"])
            month["charged_cents"] += share + (remainder if offset == 0 else 0)
    return per_asset


def still_out(store: Store, ends: datetime) -> dict[str, dict[str, int]]:
    """Rentals still out past due at the window end, per asset."""
    rows = store.fetch_all(
        "SELECT rentals.due_at AS due_at, assets.code AS asset_code "
        "FROM rentals "
        "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
        "JOIN assets ON assets.id = lines.asset_id "
        "WHERE rentals.status = 'out' AND rentals.due_at < ? "
        "ORDER BY rentals.id, assets.code",
        (format_instant(ends),),
    )
    per_asset: dict[str, dict[str, int]] = {}
    for row in rows:
        due = parse_instant(str(row["due_at"]))
        entry = per_asset.setdefault(
            str(row["asset_code"]),
            {"still_out_overdue": 0, "still_out_billable": 0, "still_out_max_days": 0},
        )
        days = late_days(due, ends, grace=LATE_GRACE)
        entry["still_out_overdue"] += 1
        entry["still_out_billable"] += 1 if days > 0 else 0
        entry["still_out_max_days"] = max(entry["still_out_max_days"], days)
    return per_asset
