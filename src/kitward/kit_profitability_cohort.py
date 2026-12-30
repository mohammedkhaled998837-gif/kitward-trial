"""Cohort loading for kit profitability: register, lines, accumulation.

Everything the report reads before shaping entries: the selected
kits and their current components, the reservation lines touched
by window charges or write-offs in split order, the per-kit exact
accumulation of charge and write-off shares, and done maintenance
per asset. Window gross, credits, write-offs and the unattributed
net ride beside so the report can reconcile against the fleet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from kitward.kit_profitability_entries import KitAccumulator, allocations
from kitward.scoped_trend_support import kit_register as _kit_register
from kitward.store import Store


@dataclass(frozen=True)
class CohortData:
    """Loaded cohort: selected kits with their window accumulation."""

    kits: list[dict[str, Any]]
    components_by_kit: dict[int, list[dict[str, Any]]]
    accumulators: dict[int, KitAccumulator]
    maintenance_by_asset: dict[int, tuple[int, int]]
    window_gross: int
    window_credits: int
    unattributed_net: int
    window_writeoff: int


def load(store: Store, start_text: str, end_text: str, kit_code: str | None) -> CohortData:
    """Load and accumulate the window cohort; unknown kit refused."""
    kits, kit_ids = _kit_register(store, kit_code)

    components_by_kit: dict[int, list[dict[str, Any]]] = {kit_id: [] for kit_id in kit_ids}
    kits_by_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        """
        SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.code AS asset_code,
               a.name AS asset_name, a.status AS status,
               a.daily_rate_cents AS daily_rate_cents,
               a.replacement_cents AS replacement_cents,
               c.code AS category_code, d.code AS depot_code
        FROM kit_items ki
        JOIN assets a ON a.id = ki.asset_id
        JOIN categories c ON c.id = a.category_id
        JOIN depots d ON d.id = a.depot_id
        ORDER BY ki.kit_id, a.code
        """
    ):
        kit_id = int(row["kit_id"])
        if kit_id in kit_ids:
            components_by_kit[kit_id].append(dict(row))
            kits_by_asset.setdefault(int(row["asset_id"]), []).append(kit_id)

    # Lines for every reservation touched by a window charge or a
    # window write-off, in split order (depot code, then asset code).
    lines_by_reservation: dict[int, list[dict[str, Any]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        WHERE rl.reservation_id IN (
            SELECT rt.reservation_id FROM charges c
            JOIN rentals rt ON rt.id = c.rental_id
            WHERE c.created_at >= ? AND c.created_at < ?
            UNION
            SELECT rt.reservation_id FROM payments p
            JOIN rentals rt ON rt.id = p.rental_id
            WHERE p.kind = 'writeoff'
              AND p.created_at >= ? AND p.created_at < ?
        )
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text, start_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(dict(row))

    accumulators = {kit_id: KitAccumulator() for kit_id in kit_ids}
    component_sets = {
        kit_id: {int(component["asset_id"]) for component in components}
        for kit_id, components in components_by_kit.items()
    }
    window_gross = window_credits = unattributed_net = 0
    for row in store.fetch_all(
        """
        SELECT c.rental_id AS rental_id, rt.reservation_id AS reservation_id,
               c.kind AS kind, c.amount_cents AS amount_cents
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        WHERE c.created_at >= ? AND c.created_at < ?
        ORDER BY c.created_at, c.id
        """,
        (start_text, end_text),
    ):
        amount = int(row["amount_cents"])
        kind = str(row["kind"])
        if amount > 0:
            window_gross += amount
        elif amount < 0:
            window_credits += -amount
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        if not lines:
            unattributed_net += amount
            continue
        line_assets = {int(line["asset_id"]) for line in lines}
        for line, cents in allocations(amount, lines):
            asset_id = int(line["asset_id"])
            for kit_id in kits_by_asset.get(asset_id, []):
                acc = accumulators[kit_id]
                if amount > 0:
                    acc.gross_cents += cents
                elif amount < 0:
                    acc.credits_cents += -cents
                acc.by_kind[kind] += cents
                acc.rental_ids.add(int(row["rental_id"]))
                acc.component_net[asset_id] = acc.component_net.get(asset_id, 0) + cents
                if component_sets[kit_id] <= line_assets:
                    acc.whole_kit_net_cents += cents
                    acc.whole_rental_ids.add(int(row["rental_id"]))

    window_writeoff = 0
    for row in store.fetch_all(
        """
        SELECT rt.reservation_id AS reservation_id, p.amount_cents AS amount_cents
        FROM payments p
        JOIN rentals rt ON rt.id = p.rental_id
        WHERE p.kind = 'writeoff'
          AND p.created_at >= ? AND p.created_at < ?
        ORDER BY p.created_at, p.id
        """,
        (start_text, end_text),
    ):
        amount = int(row["amount_cents"])
        window_writeoff += amount
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        if not lines:
            continue
        for line, cents in allocations(amount, lines):
            asset_id = int(line["asset_id"])
            for kit_id in kits_by_asset.get(asset_id, []):
                acc = accumulators[kit_id]
                acc.writeoff_cents += cents
                acc.component_writeoff[asset_id] = acc.component_writeoff.get(asset_id, 0) + cents

    maintenance_by_asset: dict[int, tuple[int, int]] = {}
    for row in store.fetch_all(
        """
        SELECT asset_id, COUNT(*) AS order_count, SUM(cost_cents) AS cost_cents
        FROM maintenance_orders
        WHERE status = 'done' AND starts_at >= ? AND starts_at < ?
        GROUP BY asset_id
        """,
        (start_text, end_text),
    ):
        maintenance_by_asset[int(row["asset_id"])] = (
            int(row["order_count"]),
            int(row["cost_cents"]),
        )

    return CohortData(
        kits=kits,
        components_by_kit=components_by_kit,
        accumulators=accumulators,
        maintenance_by_asset=maintenance_by_asset,
        window_gross=window_gross,
        window_credits=window_credits,
        unattributed_net=unattributed_net,
        window_writeoff=window_writeoff,
    )
