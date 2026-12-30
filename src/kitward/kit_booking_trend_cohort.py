"""Kit booking trend cohort loading: register, bookings, tallies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")


@dataclass(frozen=True)
class CohortData:
    kits: list[dict[str, Any]]
    components: dict[int, list[dict[str, Any]]]
    tallies: dict[int, list[dict[str, int]]]
    distinct: list[int]
    fleet_counts: list[int]


def load(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    count: int,
    wanted: str | None,
) -> CohortData:
    kits = store.fetch_all("SELECT id, code, name FROM kits ORDER BY code")
    if wanted is not None and all(str(row["code"]) != wanted for row in kits):
        raise NotFoundError(f"no kit with code {wanted!r}", code="kit_not_found")
    components: dict[int, list[dict[str, Any]]] = {int(row["id"]): [] for row in kits}
    kits_of_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.code AS asset_code, "
        "a.status AS status FROM kit_items ki JOIN assets a ON a.id = ki.asset_id "
        "ORDER BY ki.kit_id, a.code"
    ):
        kit_id, asset_id = int(row["kit_id"]), int(row["asset_id"])
        if kit_id in components:
            components[kit_id].append(dict(row))
            kits_of_asset.setdefault(asset_id, []).append(kit_id)

    # Cohort bookings with their lines, ordered for the quoted split.
    bookings: dict[int, dict[str, Any]] = {}
    for row in store.fetch_all(
        "SELECT r.id AS id, r.status AS status, r.quoted_cents AS quoted_cents, "
        "r.created_at AS created_at, r.starts_at AS starts_at, "
        "rl.asset_id AS asset_id, a.code AS asset_code, d.code AS depot_code "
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
                "status": str(row["status"]),
                "quoted_cents": int(row["quoted_cents"]),
                "created_at": parse_instant(str(row["created_at"])),
                "starts_at": parse_instant(str(row["starts_at"])),
                "lines": [],
            },
        )
        if row["asset_id"] is not None:
            booking["lines"].append(int(row["asset_id"]))

    # Per kit-month tallies; a booking counts once per kit it touches.
    def blank() -> dict[str, int]:
        return {
            "bookings": 0,
            "whole": 0,
            "quoted_cents": 0,
            "confirmed_quoted_cents": 0,
            "lead_seconds": 0,
            **{status: 0 for status in STATUSES},
        }

    tallies: dict[int, list[dict[str, int]]] = {
        kit_id: [blank() for _ in range(count)] for kit_id in components
    }
    distinct = [0] * count
    for booking in bookings.values():
        lines: list[int] = booking["lines"]
        touched = {kit_id for asset_id in lines for kit_id in kits_of_asset.get(asset_id, [])}
        if not touched:
            continue
        created: datetime = booking["created_at"]
        position = month_index[(created.year, created.month)]
        distinct[position] += 1
        status = str(booking["status"])
        confirmed = status in ("confirmed", "fulfilled")
        lead = int((booking["starts_at"] - created).total_seconds())
        quoted = int(booking["quoted_cents"])
        share, remainder = divmod(quoted, len(lines)) if lines else (0, 0)
        for kit_id in touched:
            tally = tallies[kit_id][position]
            members = {int(m["asset_id"]) for m in components[kit_id]}
            tally["bookings"] += 1
            tally["whole"] += 1 if members and members <= set(lines) else 0
            if status in STATUSES:
                tally[status] += 1
            tally["lead_seconds"] += lead
            attributed = sum(
                share + (remainder if index == 0 else 0)
                for index, asset_id in enumerate(lines)
                if kit_id in kits_of_asset.get(asset_id, [])
            )
            tally["quoted_cents"] += attributed
            if confirmed:
                tally["confirmed_quoted_cents"] += attributed

    fleet_counts = [
        sum(tallies[kit_id][pos]["bookings"] for kit_id in tallies) for pos in range(count)
    ]
    return CohortData(
        kits=kits,
        components=components,
        tallies=tallies,
        distinct=distinct,
        fleet_counts=fleet_counts,
    )
