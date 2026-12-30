"""Kit revenue trend cohort: register and charge loading.

The selected kits, their current components, and the window's
charges accumulated per kit-month and for the fleet, following the
house split rule documented in ``kit_revenue_trend``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.kit_profitability_entries import split as split
from kitward.kit_revenue_trend_reading import MonthAccumulator
from kitward.scoped_trend_support import kit_register as _kit_register
from kitward.store import Store
from kitward.timeparse import parse_instant


@dataclass(frozen=True)
class CohortData:
    """Selected kits with their components and monthly accumulators."""

    kits: list[dict[str, Any]]
    components_by_kit: dict[int, list[dict[str, Any]]]
    monthly: dict[int, dict[str, MonthAccumulator]]
    fleet: dict[str, MonthAccumulator]


def load(
    store: Store,
    start_text: str,
    end_text: str,
    kit_code: str | None,
    month_names: list[str],
) -> CohortData:
    """Load the kit cohort and accumulate the window's charges."""
    kits, kit_ids = _kit_register(store, kit_code)

    components_by_kit: dict[int, list[dict[str, Any]]] = {kit_id: [] for kit_id in kit_ids}
    kits_by_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.code AS asset_code, "
        "a.status AS status FROM kit_items ki JOIN assets a ON a.id = ki.asset_id "
        "ORDER BY ki.kit_id, a.code"
    ):
        kit_id = int(row["kit_id"])
        if kit_id in kit_ids:
            components_by_kit[kit_id].append(dict(row))
            kits_by_asset.setdefault(int(row["asset_id"]), []).append(kit_id)
    component_sets = {
        kit_id: {int(component["asset_id"]) for component in components}
        for kit_id, components in components_by_kit.items()
    }

    # Lines for every reservation touched by a window charge, in
    # split order (depot code, then asset code).
    lines_by_reservation: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id "
        "FROM reservation_lines rl JOIN assets a ON a.id = rl.asset_id "
        "JOIN depots d ON d.id = a.depot_id WHERE rl.reservation_id IN ("
        "SELECT rt.reservation_id FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ?) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        (start_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(int(row["asset_id"]))

    monthly: dict[int, dict[str, MonthAccumulator]] = {
        kit_id: {name: MonthAccumulator() for name in month_names} for kit_id in kit_ids
    }
    fleet = {name: MonthAccumulator() for name in month_names}
    for row in store.fetch_all(
        "SELECT c.id AS charge_id, c.rental_id AS rental_id, "
        "rt.reservation_id AS reservation_id, c.kind AS kind, "
        "c.amount_cents AS amount_cents, c.created_at AS created_at "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at, c.id",
        (start_text, end_text),
    ):
        amount = int(row["amount_cents"])
        kind = str(row["kind"])
        month = parse_instant(str(row["created_at"])).strftime("%Y-%m")
        charge_id, rental_id = int(row["charge_id"]), int(row["rental_id"])
        fleet[month].add_share(amount, amount, kind, charge_id, rental_id, False)
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        if not lines:
            fleet[month].unattributed_net_cents += amount
            continue
        share, remainder = split(amount, len(lines))
        line_assets = set(lines)
        for index, asset_id in enumerate(lines):
            cents = share + (remainder if index == 0 else 0)
            for kit_id in kits_by_asset.get(asset_id, []):
                whole = bool(component_sets[kit_id]) and component_sets[kit_id] <= line_assets
                monthly[kit_id][month].add_share(amount, cents, kind, charge_id, rental_id, whole)

    return CohortData(
        kits=[dict(kit) for kit in kits],
        components_by_kit=components_by_kit,
        monthly=monthly,
        fleet=fleet,
    )
