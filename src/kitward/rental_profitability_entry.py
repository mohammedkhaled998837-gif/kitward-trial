"""Per-rental entry shaping for rental profitability.

One cohort row plus its asset lines becomes the entry dict the
report ranks and totals: exact integer-cent revenue, direct costs
(depreciation, write-offs, unrecovered damage), profit, settlement
and deposit figures beside it, and the deterministic flags. The
presentation helpers keep percentages and per-day figures exact
until the final two-decimal rounding.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.rental_profitability_cohort import CHARGE_KINDS
from kitward.timeparse import parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded

__all__ = [
    "percent",
    "rental_entry",
    "two_decimals",
]


def _round_half_up(value: Fraction) -> int:
    """An exact fraction as whole cents, halves away from zero."""
    if value < 0:
        return -_round_half_up(-value)
    return (value.numerator * 2 + value.denominator) // (2 * value.denominator)


two_decimals = rounded


def rental_entry(
    row: dict[str, Any], lines: list[dict[str, Any]], life_years: int
) -> dict[str, Any]:
    checked_out = parse_instant(str(row["checked_out_at"]), field="checked_out_at")
    due = parse_instant(str(row["due_at"]), field="due_at")
    returned_text = row["returned_at"]
    returned = (
        None if returned_text is None else parse_instant(str(returned_text), field="returned_at")
    )
    still_out = str(row["status"]) == "out"
    hire_end = returned if returned is not None else due
    hire_seconds = int((hire_end - checked_out).total_seconds())
    net = int(row["net_cents"])
    writeoff = int(row["writeoff_cents"])
    cash = int(row["cash_cents"])
    refunds = int(row["refunds_cents"])
    inspection_damage = int(row["inspection_damage_cents"])
    damage_net = int(row["damage_cents"])
    unrecovered = max(0, inspection_damage - max(0, damage_net))
    replacement = sum(int(line["replacement_cents"]) for line in lines)
    depreciation = _round_half_up(
        Fraction(replacement * max(0, hire_seconds), life_years * 365 * 86400)
    )
    direct_costs = depreciation + writeoff + unrecovered
    profit = net - direct_costs
    deposit_held = int(row["deposit_held_cents"])
    deposit_refunded = int(row["deposit_refunded_cents"])
    outstanding = net - cash + refunds - writeoff
    flags: list[str] = []
    if still_out:
        flags.append("provisional")
    if profit < 0:
        flags.append("loss_making")
    if writeoff:
        flags.append("writeoff_present")
    if unrecovered:
        flags.append("unrecovered_damage")
    if not still_out and outstanding > 0:
        flags.append("outstanding")
    if deposit_refunded > deposit_held:
        flags.append("deposit_over_refunded")
    if hire_seconds < 0:
        flags.append("negative_hire_duration")
    entry: dict[str, Any] = {
        "rental_id": int(row["rental_id"]),
        "reservation_id": int(row["reservation_id"]),
        "customer_code": str(row["customer_code"]),
        "customer_name": str(row["customer_name"]),
        "depot_code": str(lines[0]["depot_code"]) if lines else None,
        "asset_codes": [str(line["asset_code"]) for line in lines],
        "category_codes": sorted({str(line["category_code"]) for line in lines}),
        "status": str(row["status"]),
        "provisional": still_out,
        "checked_out_at": str(row["checked_out_at"]),
        "due_at": str(row["due_at"]),
        "returned_at": None if returned_text is None else str(returned_text),
        "hire_seconds": hire_seconds,
        "late_seconds": (
            None if returned is None else max(0, int((returned - due).total_seconds()))
        ),
        "charge_count": int(row["charge_count"]),
        "gross_revenue_cents": int(row["gross_cents"]),
        "credits_cents": int(row["credits_cents"]),
        "net_revenue_cents": net,
        "cash_payments_cents": cash,
        "ordinary_refunds_cents": refunds,
        "writeoff_cents": writeoff,
        "outstanding_cents": outstanding,
        "collection_percent": percent(cash - refunds, net),
        "deposit_held_cents": deposit_held,
        "deposit_refunded_cents": deposit_refunded,
        "deposit_outstanding_cents": deposit_held - deposit_refunded,
        "inspection_count": int(row["inspection_count"]),
        "inspection_damage_cents": inspection_damage,
        "unrecovered_damage_cents": unrecovered,
        "replacement_value_cents": replacement,
        "depreciation_cents": depreciation,
        "direct_costs_cents": direct_costs,
        "profit_cents": profit,
        "margin_percent": percent(profit, net),
        "profit_per_hire_day_cents": (
            None if hire_seconds <= 0 else two_decimals(Fraction(profit * 86400, hire_seconds))
        ),
        "band": "profitable" if profit > 0 else "break_even" if profit == 0 else "loss_making",
        "flags": flags,
    }
    for kind in CHARGE_KINDS:
        entry[f"{kind}_cents"] = int(row[f"{kind}_cents"])
    return entry
