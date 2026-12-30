"""Entry shaping for kit profitability: accumulation and exact figures."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as two_decimals
from kitward.trend_support import split_share as split

CHARGE_KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
UNRENTABLE = ("retired", "lost")


def round_half_up(value: Fraction) -> int:
    """An exact fraction as whole cents, halves away from zero."""
    if value < 0:
        return -round_half_up(-value)
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


class KitAccumulator:
    """Running exact cents for one kit while charges stream past."""

    def __init__(self) -> None:
        self.gross_cents = 0
        self.credits_cents = 0
        self.whole_kit_net_cents = 0
        self.writeoff_cents = 0
        self.by_kind: dict[str, int] = {kind: 0 for kind in CHARGE_KINDS}
        self.rental_ids: set[int] = set()
        self.whole_rental_ids: set[int] = set()
        self.component_net: dict[int, int] = {}
        self.component_writeoff: dict[int, int] = {}


def allocations(amount_cents: int, lines: list[dict[str, Any]]) -> list[tuple[dict[str, Any], int]]:
    """One amount split across lines by the house rule."""
    share, remainder = split(amount_cents, len(lines))
    return [(line, share + (remainder if index == 0 else 0)) for index, line in enumerate(lines)]


def kit_entry(
    kit: dict[str, Any],
    components: list[dict[str, Any]],
    acc: KitAccumulator,
    maintenance_by_asset: dict[int, tuple[int, int]],
    window_seconds: int,
    life_years: int,
) -> dict[str, Any]:
    component_rows: list[dict[str, Any]] = []
    replacement = 0
    maintenance_cents = 0
    maintenance_orders = 0
    for component in components:
        asset_id = int(component["asset_id"])
        orders, cost = maintenance_by_asset.get(asset_id, (0, 0))
        asset_replacement = int(component["replacement_cents"])
        replacement += asset_replacement
        maintenance_cents += cost
        maintenance_orders += orders
        net = acc.component_net.get(asset_id, 0)
        writeoff = acc.component_writeoff.get(asset_id, 0)
        depreciation = round_half_up(
            Fraction(asset_replacement * window_seconds, life_years * 365 * 86400)
        )
        component_rows.append(dict(
            asset_code=component["asset_code"], asset_name=component["asset_name"],
            category_code=component["category_code"], depot_code=component["depot_code"],
            status=component["status"], daily_rate_cents=component["daily_rate_cents"],
            replacement_cents=asset_replacement, net_revenue_cents=net,
            maintenance_cents=cost, maintenance_orders=orders,
            writeoff_cents=writeoff, depreciation_cents=depreciation,
            profit_cents=net - cost - writeoff - depreciation,
        ))  # fmt: skip
    net_revenue = acc.gross_cents - acc.credits_cents
    depreciation_cents = round_half_up(
        Fraction(replacement * window_seconds, life_years * 365 * 86400)
    )
    direct_costs = maintenance_cents + depreciation_cents + acc.writeoff_cents
    profit = net_revenue - direct_costs
    count = len(components)
    flag_checks = (
        ("empty", count == 0),
        ("has_unrentable_component", any(c["status"] in UNRENTABLE for c in components)),
        ("loss_making", bool(count) and profit < 0),
        ("no_revenue", bool(count) and net_revenue <= 0),
        ("writeoff_present", bool(acc.writeoff_cents)),
        ("never_hired_whole", bool(count and acc.rental_ids and not acc.whole_rental_ids)),
    )
    flags = [name for name, applies in flag_checks if applies]
    per_day = Fraction(86400, window_seconds)
    entry: dict[str, Any] = dict(
        kit_code=kit["code"], kit_name=kit["name"], rank=None,
        component_count=count, empty=count == 0,
        has_unrentable_component=any(c["status"] in UNRENTABLE for c in components),
        replacement_value_cents=replacement,
        list_daily_rate_cents=sum(int(c["daily_rate_cents"]) for c in components),
        rental_count=len(acc.rental_ids), whole_kit_rentals=len(acc.whole_rental_ids),
        partial_rentals=len(acc.rental_ids - acc.whole_rental_ids),
        gross_revenue_cents=acc.gross_cents, credits_cents=acc.credits_cents,
        net_revenue_cents=net_revenue, whole_kit_net_cents=acc.whole_kit_net_cents,
        partial_net_cents=net_revenue - acc.whole_kit_net_cents,
        whole_kit_share_percent=percent(acc.whole_kit_net_cents, net_revenue),
        maintenance_cents=maintenance_cents, maintenance_orders=maintenance_orders,
        depreciation_cents=depreciation_cents, writeoff_cents=acc.writeoff_cents,
        direct_costs_cents=direct_costs, profit_cents=profit,
        margin_percent=percent(profit, net_revenue),
        return_on_replacement_percent=percent(profit, replacement),
        revenue_per_kit_day_cents=None if not count else two_decimals(net_revenue * per_day),
        profit_per_kit_day_cents=None if not count else two_decimals(profit * per_day),
        payback_years=(
            None if profit <= 0 or replacement <= 0
            else two_decimals(Fraction(replacement * window_seconds, profit * 365 * 86400))
        ),
        band=("empty" if not count else "profitable" if profit > 0
              else "break_even" if profit == 0 else "loss_making"),
        flags=flags, components=component_rows,
    )  # fmt: skip
    for kind in CHARGE_KINDS:
        entry[f"{kind}_cents"] = acc.by_kind[kind]
    return entry


def totals(entries: list[dict[str, Any]]) -> dict[str, Any]:
    money_fields = (
        "replacement_value_cents", "gross_revenue_cents", "credits_cents",
        "net_revenue_cents", "whole_kit_net_cents", "partial_net_cents",
        "maintenance_cents", "depreciation_cents", "writeoff_cents",
        "direct_costs_cents", "profit_cents",
    )  # fmt: skip
    result: dict[str, Any] = dict(
        kit_count=len(entries),
        empty_kit_count=sum(1 for e in entries if e["empty"]),
        component_slots=sum(int(e["component_count"]) for e in entries),
        profitable_count=sum(1 for e in entries if e["band"] == "profitable"),
        break_even_count=sum(1 for e in entries if e["band"] == "break_even"),
        loss_making_count=sum(1 for e in entries if e["band"] == "loss_making"),
        maintenance_orders=sum(int(e["maintenance_orders"]) for e in entries),
    )  # fmt: skip
    for field in money_fields:
        result[field] = sum(int(entry[field]) for entry in entries)
    for kind in CHARGE_KINDS:
        result[f"{kind}_cents"] = sum(int(entry[f"{kind}_cents"]) for entry in entries)
    result["margin_percent"] = percent(result["profit_cents"], result["net_revenue_cents"])
    result["whole_kit_share_percent"] = percent(
        result["whole_kit_net_cents"], result["net_revenue_cents"]
    )
    return result
