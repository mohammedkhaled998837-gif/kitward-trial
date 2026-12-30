"""Cohort loading for the kit demand trend report.

The register read and set-based query behind the report: every kit
with its current components (an asset in two kits listed in both),
then gross clipped component-seconds of ``confirmed`` and
``fulfilled`` lines overlapping the half-open window, each second
attributed to the UTC month it falls in, splitting lines at month
boundaries, so kit months sum to the kit total exactly. Per
kit-month the demand seconds, line count, and reservation-to-assets
touching map are kept beside the distinct-component demand and the
fleet reservation set, so whole-kit and partial reservations and
the distinct reconciliation read from the same pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from kitward.category_demand_trend_cohort import month_segments
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant


@dataclass(frozen=True)
class CohortData:
    """Everything the report assembly reads from the register."""

    kits: list[dict[str, Any]]
    components: dict[int, list[dict[str, Any]]]
    kits_of_asset: dict[int, list[int]]
    demand: dict[int, list[int]]
    lines: dict[int, list[int]]
    seen: dict[int, list[dict[int, set[int]]]]
    distinct_demand: list[int]
    fleet_seen: list[set[int]]


def load(
    store: Store,
    starts: datetime,
    ends: datetime,
    segments: list[tuple[int, int, int]],
    wanted: str | None,
) -> CohortData:
    """Load kits, components, and per kit-month demand for the window."""
    month_index = {(year, month): pos for pos, (year, month, _) in enumerate(segments)}
    count = len(segments)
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

    # Per kit-month: demand seconds, lines, and reservation -> assets.
    demand: dict[int, list[int]] = {kit_id: [0] * count for kit_id in components}
    lines: dict[int, list[int]] = {kit_id: [0] * count for kit_id in components}
    seen: dict[int, list[dict[int, set[int]]]] = {
        kit_id: [dict() for _ in range(count)] for kit_id in components
    }
    distinct_demand = [0] * count
    fleet_seen: list[set[int]] = [set() for _ in range(count)]
    for row in store.fetch_all(
        "SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id, "
        "r.starts_at AS starts_at, r.ends_at AS ends_at "
        "FROM reservation_lines rl JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE r.status IN ('confirmed', 'fulfilled') AND r.starts_at < ? AND r.ends_at > ?",
        (format_instant(ends), format_instant(starts)),
    ):
        asset_id = int(row["asset_id"])
        if asset_id not in kits_of_asset:
            continue
        clipped_start = max(parse_instant(str(row["starts_at"])), starts)
        clipped_end = min(parse_instant(str(row["ends_at"])), ends)
        if clipped_start >= clipped_end:
            continue
        reservation_id = int(row["reservation_id"])
        for year, month, segment in month_segments(clipped_start, clipped_end):
            position = month_index[(year, month)]
            distinct_demand[position] += segment
            fleet_seen[position].add(reservation_id)
            for kit_id in kits_of_asset[asset_id]:
                demand[kit_id][position] += segment
                lines[kit_id][position] += 1
                seen[kit_id][position].setdefault(reservation_id, set()).add(asset_id)
    return CohortData(
        kits=kits,
        components=components,
        kits_of_asset=kits_of_asset,
        demand=demand,
        lines=lines,
        seen=seen,
        distinct_demand=distinct_demand,
        fleet_seen=fleet_seen,
    )
