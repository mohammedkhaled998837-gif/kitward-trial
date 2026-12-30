"""Cohort loading for the kit cancellation trend.

The kit register (kits, their components, and the kits each asset
belongs to) and the per-kit-month tallies over reservations created
in the window: whole against partial, lost quoted cents by the house
split rule, released component seconds, and cancellation notice from
the earliest audit row, with distinct bookings beside the
kit-attributed counts.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_cancellation_trend import _LOST, _STATUSES
from kitward.scoped_trend_support import cohort_blank_fn
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

SHORT_NOTICE_SECONDS = 48 * 3600


blank_month = cohort_blank_fn(
    ("zero", _STATUSES),
    ("zero", "bookings whole whole_lost released_seconds quoted_lost_cents"),
    ("zero", "notice_seconds notice_known short_notice unknown_notice"),
    ("set", "customers"),
)


def cohort(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    components: dict[int, list[dict[str, Any]]],
    kits_of_asset: dict[int, list[int]],
) -> tuple[dict[int, list[dict[str, Any]]], list[int], list[int]]:
    """Cohort figures per kit-month, plus distinct bookings and lost."""
    count = len(month_index)
    bookings: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT r.id AS id, r.customer_id AS customer_id, r.status AS status, "
        "r.quoted_cents AS quoted_cents, r.created_at AS created_at, "
        "r.starts_at AS starts_at, r.ends_at AS ends_at, rl.asset_id AS asset_id, "
        "(SELECT MIN(audit.created_at) FROM audit_log AS audit "
        "WHERE audit.entity = 'reservation' AND audit.entity_id = r.id "
        "AND audit.action = 'reservation.cancelled') AS cancelled_at "
        "FROM reservations r "
        "LEFT JOIN reservation_lines rl ON rl.reservation_id = r.id "
        "LEFT JOIN assets a ON a.id = rl.asset_id "
        "LEFT JOIN depots d ON d.id = a.depot_id "
        "WHERE r.created_at >= ? AND r.created_at < ? "
        "ORDER BY r.id, d.code, a.code",
        (format_instant(starts), format_instant(ends)),
    ):
        booking = bookings.setdefault(
            int(row["id"]),
            {
                "customer_id": int(row["customer_id"]),
                "status": str(row["status"]),
                "quoted_cents": int(row["quoted_cents"]),
                "created_at": parse_instant(str(row["created_at"])),
                "starts_at": parse_instant(str(row["starts_at"])),
                "ends_at": parse_instant(str(row["ends_at"])),
                "cancelled_at": row["cancelled_at"],
                "lines": [],
            },
        )
        if row["asset_id"] is not None:
            booking["lines"].append(int(row["asset_id"]))
    tallies: dict[int, list[dict[str, Any]]] = {
        kit_id: [blank_month() for _ in range(count)] for kit_id in components
    }
    distinct = [0] * count
    distinct_lost = [0] * count
    for booking in bookings.values():
        lines: list[int] = booking["lines"]
        touched = {kit_id for asset_id in lines for kit_id in kits_of_asset.get(asset_id, [])}
        if not touched:
            continue
        created: datetime = booking["created_at"]
        position = month_index[(created.year, created.month)]
        status = str(booking["status"])
        distinct[position] += 1
        if status in _LOST:
            distinct_lost[position] += 1
        share, remainder = divmod(int(booking["quoted_cents"]), len(lines))
        hire_seconds = int((booking["ends_at"] - booking["starts_at"]).total_seconds())
        for kit_id in touched:
            month = tallies[kit_id][position]
            members = {int(m["asset_id"]) for m in components[kit_id]}
            held = [index for index, asset_id in enumerate(lines) if asset_id in members]
            whole = bool(members) and members <= set(lines)
            month["bookings"] += 1
            month["whole"] += 1 if whole else 0
            if status in _STATUSES:
                month[status] += 1
            month["customers"].add(int(booking["customer_id"]))
            if status in _LOST:
                month["whole_lost"] += 1 if whole else 0
                month["released_seconds"] += hire_seconds * len(held)
                month["quoted_lost_cents"] += sum(
                    share + (remainder if index == 0 else 0) for index in held
                )
            if status == "cancelled":
                if booking["cancelled_at"] is None:
                    month["unknown_notice"] += 1
                else:
                    notice = int(
                        (
                            booking["starts_at"] - parse_instant(str(booking["cancelled_at"]))
                        ).total_seconds()
                    )
                    month["notice_seconds"] += notice
                    month["notice_known"] += 1
                    if notice < SHORT_NOTICE_SECONDS:
                        month["short_notice"] += 1
    return tallies, distinct, distinct_lost
