"""Kit profit trend: monthly bundle profit and where it is heading.

Read-only, exact integer cents; percentages and trend figures are exact fractions
rounded half-up to two decimals only for reporting. Each month is the kit
profitability account for that UTC calendar month: revenue is a billing-period view
(charge created in the month, inside the half-open window), split evenly across its
rental's lines, truncating toward zero with the sign-carrying remainder on the first
line ordered by depot code then asset code -- the house split rule -- and a kit
collects its components' shares. Costs: ``done`` maintenance starting in the month on
components at full cost; depreciation, replacement straight-line over ``life_years``
365-day years for the month segment, rounded half-up once per kit-month (so the
monthly sum can differ by a cent or two from kit profitability, which rounds once
per kit); write-offs created in the month, split like charges (unlinked ones reach
no kit, reported beside the totals). Profit is net revenue less those three --
contribution after upkeep, capital wear and bad debt, not full net profit. Deposits
are custody, nowhere; a line-less charge is unattributed. Whole-kit revenue is the
share of charges whose lines include every component; the rest is partial.
Membership is the current register and an asset in several kits counts in each, so
kit-attributed cents can exceed the window fleet total, reported beside them.
Months are zero-filled, partly covered ones ``complete: False``, never scaled up; a
silent month still bears depreciation, so it can show a real loss. Direction
compares the least-squares slope with mean absolute monthly profit (beyond five
percent ``improving``/``declining``, inside ``stable``, fewer than two active months
``insufficient_data``). Empty kits rank last, unranked. ``limit`` caps the list only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.kit_profit_trend_entry import kit_entry as _kit_entry
from kitward.kit_profit_trend_entry import totals as _totals
from kitward.kit_profit_trend_reading import CHARGE_KINDS as _CHARGE_KINDS
from kitward.kit_profit_trend_reading import MonthAccumulator as _MonthAccumulator
from kitward.kit_profit_trend_reading import month_row as _month_row
from kitward.kit_profit_trend_reading import month_segments as _month_segments
from kitward.kit_profit_trend_reading import walk as _walk
from kitward.kit_profitability import _checked_int, _moment, _percent
from kitward.scoped_trend_support import kit_register as _kit_register
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_rate_single_fn as _rate_single_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import split_parts as _split_parts
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import require_window_cap

__all__ = [
    "Instant",
    "kit_profit_trend",
    "kit_profit_trend_report",
    "kit_profit_trend_rows",
]

Instant = datetime | str
_MAX_LIMIT, _MAX_LIFE_YEARS = 1000, 100


def kit_profit_trend_report(store: Store, starts_at: Instant, ends_at: Instant, *,
                            life_years: int = 10, kit_code: str | None = None,
                            limit: int | None = None) -> dict[str, Any]:  # fmt: skip
    """Ranked monthly kit profit trend; read-only. Kits rank by profit,
    then net revenue, then code; empty kits unranked last. ``limit``
    caps the list only, ``kit_code`` narrows to one kit."""
    start, end = _ordered_window(starts_at, ends_at, _moment)
    require_window_cap(start, end)
    checked_life = _checked_int(life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS)
    checked_limit = (
        None if limit is None else _checked_int(limit, field="limit", minimum=1, maximum=_MAX_LIMIT)
    )
    window_seconds = int((end - start).total_seconds())
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    month_names = [str(segment["month"]) for segment in segments]

    kits, kit_ids = _kit_register(store, kit_code)
    components_by_kit: dict[int, list[dict[str, Any]]] = {kit_id: [] for kit_id in kit_ids}
    kits_by_asset: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.status AS status, "
        "a.replacement_cents AS replacement_cents FROM kit_items ki "
        "JOIN assets a ON a.id = ki.asset_id ORDER BY ki.kit_id, a.code"
    ):
        kit_id = int(row["kit_id"])
        if kit_id in kit_ids:
            components_by_kit[kit_id].append(dict(row))
            kits_by_asset.setdefault(int(row["asset_id"]), []).append(kit_id)
    component_sets = {kit_id: {int(c["asset_id"]) for c in components}
                      for kit_id, components in components_by_kit.items()}  # fmt: skip

    # Lines for every reservation touched by a window charge or
    # write-off, in split order (depot code, then asset code).
    lines_by_reservation: dict[int, list[int]] = {}
    for row in store.fetch_all(
        "SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id "
        "FROM reservation_lines rl JOIN assets a ON a.id = rl.asset_id "
        "JOIN depots d ON d.id = a.depot_id WHERE rl.reservation_id IN ("
        "SELECT rt.reservation_id FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? UNION "
        "SELECT rt.reservation_id FROM payments p JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.kind = 'writeoff' AND p.created_at >= ? AND p.created_at < ?) "
        "ORDER BY rl.reservation_id, d.code, a.code",
        (start_text, end_text, start_text, end_text),
    ):
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(int(row["asset_id"]))

    monthly: dict[int, dict[str, _MonthAccumulator]] = {
        kit_id: {name: _MonthAccumulator() for name in month_names} for kit_id in kit_ids
    }
    fleet = {name: _MonthAccumulator() for name in month_names}
    for row in store.fetch_all(
        "SELECT c.id AS charge_id, c.rental_id AS rental_id, "
        "rt.reservation_id AS reservation_id, c.kind AS kind, "
        "c.amount_cents AS amount_cents, c.created_at AS created_at "
        "FROM charges c JOIN rentals rt ON rt.id = c.rental_id "
        "WHERE c.created_at >= ? AND c.created_at < ? ORDER BY c.created_at, c.id",
        (start_text, end_text),
    ):
        amount, kind = int(row["amount_cents"]), str(row["kind"])
        month = parse_instant(str(row["created_at"])).strftime("%Y-%m")
        charge_id, rental_id = int(row["charge_id"]), int(row["rental_id"])
        fleet[month].add_share(amount, amount, kind, charge_id, rental_id, False)
        lines = lines_by_reservation.get(int(row["reservation_id"]), [])
        if not lines:
            fleet[month].unattributed_net_cents += amount
            continue
        line_assets = set(lines)
        for cents, asset_id in _split_parts(amount, lines):
            for kit_id in kits_by_asset.get(asset_id, []):
                whole = bool(component_sets[kit_id]) and component_sets[kit_id] <= line_assets
                monthly[kit_id][month].add_share(amount, cents, kind, charge_id, rental_id, whole)

    window_writeoff = unlinked_writeoff = 0
    for row in store.fetch_all(
        "SELECT p.id AS payment_id, rt.reservation_id AS reservation_id, "
        "p.amount_cents AS amount_cents, p.created_at AS created_at FROM payments p "
        "LEFT JOIN rentals rt ON rt.id = p.rental_id "
        "WHERE p.kind = 'writeoff' AND p.created_at >= ? AND p.created_at < ? "
        "ORDER BY p.created_at, p.id",
        (start_text, end_text),
    ):
        amount = int(row["amount_cents"])
        window_writeoff += amount
        month = parse_instant(str(row["created_at"])).strftime("%Y-%m")
        fleet[month].writeoff_cents += amount
        fleet[month].writeoff_ids.add(int(row["payment_id"]))
        lines = (lines_by_reservation.get(int(row["reservation_id"]), [])
                 if row["reservation_id"] is not None else [])  # fmt: skip
        if not lines:
            unlinked_writeoff += amount
            continue
        for cents, asset_id in _split_parts(amount, lines):
            for kit_id in kits_by_asset.get(asset_id, []):
                acc = monthly[kit_id][month]
                acc.writeoff_cents += cents
                acc.writeoff_ids.add(int(row["payment_id"]))

    window_maintenance = 0
    for row in store.fetch_all(
        "SELECT asset_id, starts_at, cost_cents FROM maintenance_orders "
        "WHERE status = 'done' AND starts_at >= ? AND starts_at < ? ORDER BY starts_at, id",
        (start_text, end_text),
    ):
        cost = int(row["cost_cents"])
        window_maintenance += cost
        month = parse_instant(str(row["starts_at"])).strftime("%Y-%m")
        fleet[month].maintenance_cents += cost
        fleet[month].maintenance_orders += 1
        for kit_id in kits_by_asset.get(int(row["asset_id"]), []):
            acc = monthly[kit_id][month]
            acc.maintenance_cents += cost
            acc.maintenance_orders += 1

    entries = [_kit_entry(dict(kit), components_by_kit[int(kit["id"])],
                          monthly[int(kit["id"])], segments, window_seconds, checked_life)
               for kit in kits]  # fmt: skip
    ranked = _rank_entries(
        [entry for entry in entries if not entry["empty"]],
        lambda e: (-int(e["profit_cents"]), -int(e["net_revenue_cents"]), e["kit_code"]),
    )
    ordered = ranked + [entry for entry in entries if entry["empty"]]

    fleet_months = [_month_row(segment, fleet[str(segment["month"])], 0) for segment in segments]
    for index, (row, segment) in enumerate(zip(fleet_months, segments, strict=True)):
        # Kit-attributed sums beside the window figures they can exceed
        # through overlap; fleet profit is the kit-attributed sum.
        kit_months = [entry["months"][index] for entry in entries]
        row["unattributed_net_cents"] = fleet[str(segment["month"])].unattributed_net_cents
        sums = _month_sums(
            kit_months,
            (
                "net_cents",
                "maintenance_cents",
                "depreciation_cents",
                "writeoff_cents",
                "profit_cents",
                "whole_kit_net_cents",
            ),
        )
        row["kit_attributed_net_cents"] = sums["net_cents"]
        for field in ("maintenance", "depreciation", "writeoff", "profit"):
            row[f"kit_{field}_cents"] = sums[f"{field}_cents"]
        row["active_kits"] = sum(1 for m in kit_months if m["active"])
        row["whole_kit_net_cents"] = sums["whole_kit_net_cents"]
        row["partial_net_cents"] = row["kit_attributed_net_cents"] - row["whole_kit_net_cents"]
        row["whole_kit_share_percent"] = _percent(
            row["whole_kit_net_cents"], row["kit_attributed_net_cents"]
        )
        row["profit_cents"], row["active"] = (
            row["kit_profit_cents"],
            any(m["active"] for m in kit_months),
        )
    _walk(fleet_months)
    totals = _totals(entries, fleet_months)
    totals["window_maintenance_cents"] = window_maintenance
    totals["window_writeoff_cents"] = window_writeoff
    totals["unlinked_writeoff_cents"] = unlinked_writeoff
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return dict(starts_at=start_text, ends_at=end_text, window_seconds=window_seconds,
                life_years=checked_life, kits=shown, fleet_months=fleet_months,
                totals=totals)  # fmt: skip


kit_profit_trend = _rate_single_fn(
    kit_profit_trend_report, {"window_seconds": None, "life_years": None}, pick=True
)


_ROW_KEYS = ("month", "month_start", "month_end", "complete", "gross_cents", "credits_cents",
        "net_cents", "whole_kit_net_cents", "partial_net_cents", "whole_kit_share_percent",
        "maintenance_cents", "maintenance_orders", "depreciation_cents", "writeoff_cents",
        "direct_costs_cents", "profit_cents", "margin_percent", "charge_count",
        "rental_count", "whole_kit_rentals", "partial_rentals", "writeoff_count",
        "cumulative_profit_cents", "change_cents", "change_percent",
        *(f"{kind}_cents" for kind in _CHARGE_KINDS))  # fmt: skip
kit_profit_trend_rows = _scoped_rows_fn(
    "kit",
    "report must come from kit_profit_trend_report",
    _ROW_KEYS,
    entry_fields=("kit_code",),
    required_entry_keys=("kit_code",),
    required_period_keys=_ROW_KEYS,
)
