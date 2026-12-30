"""Depot inventory position loading.

Where each asset physically is at an instant, judged from the
rental and transfer registers, plus which assets a maintenance
order covers then. The report module piles these positions by
home depot and category; this layer only reads.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.store import Store
from kitward.timeparse import parse_instant


def positions(store: Store, as_of: datetime) -> dict[int, dict[str, Any]]:
    """Where each asset physically is at ``as_of``, keyed by asset id.

    In transit outranks out on hire (dispatch refuses an asset that
    is out, so both at once means direct table writes; the truck
    wins and the conflict is flagged in the reasons).
    """
    found: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT rl.asset_id, r.checked_out_at, r.due_at, r.returned_at "
        "FROM rentals r JOIN reservation_lines rl ON rl.reservation_id = r.reservation_id"
    ):
        start = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
        if start > as_of:
            continue
        if row["returned_at"] is not None:
            returned = parse_instant(str(row["returned_at"]), field="returned_at")
            if returned <= as_of:
                continue
        due = parse_instant(str(row["due_at"]), field="due_at")
        found[int(row["asset_id"])] = {
            "position": "out_on_hire",
            "since": start,
            "expected_back": due,
            "overdue": due < as_of,
            "peer_depot": None,
        }
    for row in store.fetch_all(
        "SELECT t.asset_id, t.starts_at, t.ends_at, t.status, "
        "fd.code AS from_code, td.code AS to_code FROM transfers t "
        "JOIN depots fd ON fd.id = t.from_depot_id "
        "JOIN depots td ON td.id = t.to_depot_id "
        "WHERE t.status IN ('planned', 'in_transit')"
    ):
        start = parse_instant(str(row["starts_at"]), field="starts_at")
        end = parse_instant(str(row["ends_at"]), field="ends_at")
        entry = found.setdefault(int(row["asset_id"]), {"position": "on_hand"})
        if row["status"] == "in_transit" and start <= as_of:
            entry.update(
                position="in_transit_out",
                since=start,
                expected_back=end,
                overdue=end < as_of,
                peer_depot=str(row["to_code"]),
                from_depot=str(row["from_code"]),
            )
        elif row["status"] == "planned" and start > as_of:
            entry.setdefault("planned_moves", []).append(
                {
                    "from_depot": str(row["from_code"]),
                    "to_depot": str(row["to_code"]),
                    "starts_at": start,
                    "ends_at": end,
                }
            )
    return found


def maintenance_covering(store: Store, as_of: datetime) -> set[int]:
    covering: set[int] = set()
    for row in store.fetch_all(
        "SELECT asset_id, starts_at, ends_at, status FROM maintenance_orders "
        "WHERE status IN ('scheduled', 'in_progress')"
    ):
        start = parse_instant(str(row["starts_at"]), field="starts_at")
        end = parse_instant(str(row["ends_at"]), field="ends_at")
        if start <= as_of < end or (row["status"] == "in_progress" and start <= as_of):
            covering.add(int(row["asset_id"]))
    return covering
