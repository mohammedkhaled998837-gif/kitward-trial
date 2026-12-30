"""Kit late trend cohort: returned and still-out loading.

The loading layer behind the kit late trend report: the rental-line
queries grouped per rental in depot-then-asset split order, the
per-kit-month tallies of returned rentals (whole and partial,
billable late days and raw overrun per held component line, expected
cents from snapshotted rates, charged cents split by the house rule),
and the rentals still out past due at the window end, with distinct
counts beside the kit-attributed figures in both.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.rentals import LATE_GRACE
from kitward.scoped_trend_support import cohort_blank_fn
from kitward.scoped_trend_support import grouped_rental_lines as rentals
from kitward.store import Store
from kitward.timeparse import format_instant, late_days, parse_instant

blank_month = cohort_blank_fn(
    ("set", "customers"),
    ("zero", "max_late_days returns whole whole_late late within_grace early on_time"),
    ("zero", "late_days late_seconds expected_cents charged_cents"),
)


_RENTAL_LINES = (
    "SELECT rentals.id AS rental_id, reservations.customer_id AS customer_id, "
    "rentals.due_at AS due_at, rentals.returned_at AS returned_at, "
    "lines.asset_id AS asset_id, lines.daily_rate_cents AS daily_rate_cents, "
    "(SELECT COALESCE(SUM(charges.amount_cents), 0) FROM charges "
    "WHERE charges.rental_id = rentals.id AND charges.kind = 'late') AS charged_cents "
    "FROM rentals "
    "JOIN reservations ON reservations.id = rentals.reservation_id "
    "JOIN reservation_lines AS lines ON lines.reservation_id = rentals.reservation_id "
    "JOIN assets ON assets.id = lines.asset_id "
    "JOIN depots ON depots.id = assets.depot_id "
)
_RETURNED_QUERY = (
    _RENTAL_LINES + "WHERE rentals.status = 'returned' "
    "AND rentals.returned_at >= ? AND rentals.returned_at < ? "
    "ORDER BY rentals.id, depots.code, assets.code"
)
_OUT_QUERY = (
    _RENTAL_LINES + "WHERE rentals.status = 'out' AND rentals.due_at < ? "
    "ORDER BY rentals.id, depots.code, assets.code"
)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, list[dict[str, Any]]], list[int], list[int]]:
    """Returned-rental figures per kit-month, plus distinct counts."""
    count = len(month_index)
    tallies: dict[int, list[dict[str, Any]]] = {
        kit_id: [blank_month() for _ in range(count)] for kit_id in components
    }
    distinct = [0] * count
    distinct_late = [0] * count
    grouped = rentals(store, _RETURNED_QUERY, (format_instant(starts), format_instant(ends)))
    for lines in grouped.values():
        asset_ids = [int(row["asset_id"]) for row in lines]
        touched = {kit_id for asset_id in asset_ids for kit_id in kits_of_asset.get(asset_id, [])}
        if not touched:
            continue
        first = lines[0]
        due = parse_instant(str(first["due_at"]))
        returned = parse_instant(str(first["returned_at"]))
        position = month_index[(returned.year, returned.month)]
        days = late_days(due, returned, grace=LATE_GRACE)
        overrun = max(0, int((returned - due).total_seconds()))
        share, remainder = divmod(int(first["charged_cents"]), len(lines))
        distinct[position] += 1
        distinct_late[position] += 1 if days > 0 else 0
        for kit_id in touched:
            month = tallies[kit_id][position]
            members = {int(m["asset_id"]) for m in components[kit_id]}
            held = [index for index, asset_id in enumerate(asset_ids) if asset_id in members]
            whole = bool(members) and members <= set(asset_ids)
            month["returns"] += 1
            month["whole"] += 1 if whole else 0
            month["customers"].add(int(first["customer_id"]))
            if days > 0:
                month["late"] += 1
                month["whole_late"] += 1 if whole else 0
            elif returned > due:
                month["within_grace"] += 1
            elif returned < due:
                month["early"] += 1
                month["on_time"] += 1
            else:
                month["on_time"] += 1
            month["late_days"] += days * len(held)
            month["late_seconds"] += overrun * len(held)
            month["max_late_days"] = max(int(month["max_late_days"]), days)
            month["expected_cents"] += days * sum(
                int(lines[index]["daily_rate_cents"]) for index in held
            )
            month["charged_cents"] += sum(
                share + (remainder if index == 0 else 0) for index in held
            )
    return tallies, distinct, distinct_late


def still_out(
    store: Store,
    ends: datetime,
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, dict[str, int]], int, int]:
    """Rentals still out past due at the window end, per kit."""
    per_kit: dict[int, dict[str, int]] = {
        kit_id: {
            "still_out_overdue": 0,
            "still_out_whole": 0,
            "still_out_billable": 0,
            "still_out_max_days": 0,
        }
        for kit_id in components
    }
    distinct = distinct_billable = 0
    grouped = rentals(store, _OUT_QUERY, (format_instant(ends),))
    for lines in grouped.values():
        asset_ids = [int(row["asset_id"]) for row in lines]
        touched = {kit_id for asset_id in asset_ids for kit_id in kits_of_asset.get(asset_id, [])}
        if not touched:
            continue
        due = parse_instant(str(lines[0]["due_at"]))
        days = late_days(due, ends, grace=LATE_GRACE)
        distinct += 1
        distinct_billable += 1 if days > 0 else 0
        for kit_id in touched:
            members = {int(m["asset_id"]) for m in components[kit_id]}
            entry = per_kit[kit_id]
            entry["still_out_overdue"] += 1
            entry["still_out_whole"] += 1 if members and members <= set(asset_ids) else 0
            entry["still_out_billable"] += 1 if days > 0 else 0
            entry["still_out_max_days"] = max(entry["still_out_max_days"], days)
    return per_kit, distinct, distinct_billable
