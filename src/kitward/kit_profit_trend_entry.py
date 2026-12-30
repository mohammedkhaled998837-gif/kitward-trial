"""Kit profit trend entry shaping: one kit's monthly account and the
report totals beside the fleet months."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.kit_profit_trend_reading import (
    CHARGE_KINDS,
    MonthAccumulator,
    month_row,
    rounded,
    trend,
    walk,
)
from kitward.kit_profitability import _percent, _round_half_up

__all__ = ["kit_entry", "totals"]

_UNRENTABLE = ("retired", "lost")


def kit_entry(kit: dict[str, Any], components: list[dict[str, Any]],
              monthly: dict[str, MonthAccumulator], segments: list[dict[str, Any]],
              window_seconds: int, life_years: int) -> dict[str, Any]:  # fmt: skip
    replacement = sum(int(c["replacement_cents"]) for c in components)
    months = [month_row(segment, monthly[str(segment["month"])],
                        _round_half_up(Fraction(replacement * int(segment["seconds"]),
                                                life_years * 365 * 86400)))
              for segment in segments]  # fmt: skip
    walk(months)
    reading = trend(months)
    gross = sum(int(m["gross_cents"]) for m in months)
    credits = sum(int(m["credits_cents"]) for m in months)
    net, whole = gross - credits, sum(int(m["whole_kit_net_cents"]) for m in months)
    maintenance = sum(int(m["maintenance_cents"]) for m in months)
    depreciation = sum(int(m["depreciation_cents"]) for m in months)
    writeoff = sum(int(m["writeoff_cents"]) for m in months)
    direct, profit = (
        maintenance + depreciation + writeoff,
        net - maintenance - depreciation - writeoff,
    )
    rental_ids: set[int] = set()
    whole_rental_ids: set[int] = set()
    charge_ids: set[int] = set()
    for acc in monthly.values():
        rental_ids |= acc.rental_ids
        whole_rental_ids |= acc.whole_rental_ids
        charge_ids |= acc.charge_ids
    count = len(components)
    flag_checks = (("empty", count == 0),
                   ("has_unrentable_component",
                    any(c["status"] in _UNRENTABLE for c in components)),
                   ("declining", reading["direction"] == "declining"),
                   ("loss_making", bool(count) and profit < 0),
                   ("no_revenue", bool(count) and net <= 0),
                   ("writeoff_present", bool(writeoff)),
                   ("never_hired_whole", bool(count and rental_ids and not whole_rental_ids)),
                   ("mostly_partial", bool(count) and net - whole > whole and net > 0),
                   ("silent_latest_month",
                    bool(count and months and not months[-1]["active"])))  # fmt: skip
    per_day = Fraction(86400, window_seconds)
    entry: dict[str, Any] = dict(
        kit_code=kit["code"], kit_name=kit["name"], rank=None,
        component_count=count, empty=count == 0,
        has_unrentable_component=any(c["status"] in _UNRENTABLE for c in components),
        replacement_value_cents=replacement, gross_revenue_cents=gross,
        credits_cents=credits, net_revenue_cents=net, whole_kit_net_cents=whole,
        partial_net_cents=net - whole, whole_kit_share_percent=_percent(whole, net),
        maintenance_cents=maintenance,
        maintenance_orders=sum(int(m["maintenance_orders"]) for m in months),
        depreciation_cents=depreciation, writeoff_cents=writeoff,
        direct_costs_cents=direct, profit_cents=profit, margin_percent=_percent(profit, net),
        return_on_replacement_percent=_percent(profit, replacement),
        revenue_per_kit_day_cents=None if not count else rounded(net * per_day),
        profit_per_kit_day_cents=None if not count else rounded(profit * per_day),
        charge_count=len(charge_ids), rental_count=len(rental_ids),
        whole_kit_rentals=len(whole_rental_ids),
        partial_rentals=len(rental_ids - whole_rental_ids),
        band=("empty" if not count else "profitable" if profit > 0
              else "break_even" if profit == 0 else "loss_making"),
        flags=[name for name, applies in flag_checks if applies],
        months=months, **reading)  # fmt: skip
    for kind in CHARGE_KINDS:
        entry[f"{kind}_cents"] = sum(int(m[f"{kind}_cents"]) for m in months)
    return entry


def totals(entries: list[dict[str, Any]], fleet_months: list[dict[str, Any]]) -> dict[str, Any]:
    reading = trend(fleet_months)
    result: dict[str, Any] = dict(
        kit_count=len(entries), empty_kit_count=sum(1 for e in entries if e["empty"]),
        component_slots=sum(int(e["component_count"]) for e in entries),
        **{f"{band}_count": sum(1 for e in entries if e["band"] == band)
           for band in ("profitable", "break_even", "loss_making")},
        **{f"{direction}_count": sum(1 for e in entries if e["direction"] == direction)
           for direction in ("improving", "stable", "declining", "insufficient_data")},
        window_gross_cents=sum(int(m["gross_cents"]) for m in fleet_months),
        window_credits_cents=sum(int(m["credits_cents"]) for m in fleet_months),
        window_net_cents=sum(int(m["net_cents"]) for m in fleet_months),
        unattributed_net_cents=sum(int(m["unattributed_net_cents"]) for m in fleet_months),
        fleet_slope_cents_per_month=reading["slope_cents_per_month"],
        fleet_direction=reading["direction"],
        fleet_mean_monthly_profit_cents=reading["mean_monthly_profit_cents"],
        fleet_momentum_cents=reading["momentum_cents"],
        fleet_volatility_cents=reading["volatility_cents"],
        fleet_peak_month=reading["peak_month"],
        fleet_trough_month=reading["trough_month"])  # fmt: skip
    for field in ("net_revenue", "gross_revenue", "credits", "whole_kit_net", "partial_net",
                  "maintenance", "depreciation", "writeoff", "direct_costs", "profit"):  # fmt: skip
        key = {"net_revenue": "kit_attributed_net_cents", "gross_revenue": "kit_gross_cents",
               "credits": "kit_credits_cents"}.get(field, f"kit_{field}_cents"
               if field in ("maintenance", "depreciation", "writeoff", "direct_costs", "profit")
               else f"{field}_cents")  # fmt: skip
        result[key] = sum(int(e[f"{field}_cents"]) for e in entries)
    attributed = result["kit_attributed_net_cents"]
    result["whole_kit_share_percent"] = _percent(result["whole_kit_net_cents"], attributed)
    result["margin_percent"] = _percent(result["kit_profit_cents"], attributed)
    return result
