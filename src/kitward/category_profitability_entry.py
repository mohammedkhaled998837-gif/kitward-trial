"""Per-category entry shaping and fleet totals for profitability.

The report module owns window validation, revenue composition and
cohort loading; this module turns the loaded buckets and revenue
rows into ranked category entries (shares and rank assigned, exact
weighted-capital/exposure/booked figures riding beside under
private keys for the totals) and the fleet totals over them.
Behaviour is defined by :mod:`kitward.category_profitability`.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.category_profitability_cohort import (
    CHARGE_KINDS,
    DAY_SECONDS,
    UNATTRIBUTED,
    Category,
    band,
    percent,
    round_half_up,
    two_decimals,
)


def ranked_rows(
    buckets: dict[str, Category],
    revenue: dict[str, dict[str, Any]],
    names: dict[str, str],
    *,
    writeoffs: int,
    window_seconds: int,
) -> list[dict[str, Any]]:
    """One shaped entry per bucket, shares and rank assigned."""
    rows: list[dict[str, Any]] = []
    for code, entry in buckets.items():
        source = revenue.get(code, {})
        gross = int(source.get("gross_cents", 0))
        credits = int(source.get("credits_cents", 0))
        net = int(source.get("total_cents", 0))
        depreciation = round_half_up(entry.depreciation)
        row_writeoffs = writeoffs if code == UNATTRIBUTED else 0
        direct_costs = entry.maintenance_cents + depreciation + row_writeoffs
        profit = net - direct_costs
        booked, exposure = entry.booked_seconds, entry.exposure_seconds
        utilisation = Fraction(booked * 100, exposure) if exposure > 0 else None
        reasons: list[str] = []
        if net <= 0 and (gross or credits):
            reasons.append("negative_net_revenue")
        if profit < 0:
            reasons.append("loss_making")
        if gross > 0 and credits * 10 > gross:
            reasons.append("credits_high")
        if net > 0 and entry.maintenance_cents * 4 > net:
            reasons.append("maintenance_heavy")
        if net > 0 and depreciation > net:
            reasons.append("depreciation_heavy")
        if entry.capital_cents > 0 and booked == 0:
            reasons.append("idle_capital")
        elif utilisation is not None and utilisation < 20:
            reasons.append("low_utilisation")
        if code == UNATTRIBUTED and row_writeoffs:
            reasons.append("writeoffs_unattributed")
        rows.append(
            {
                "category_code": code,
                "name": names.get(code, "Unattributed"),
                "asset_count": entry.asset_count,
                "charge_count": int(source.get("charge_count", 0)),
                "rental_count": int(source.get("rental_count", 0)),
                "gross_revenue_cents": gross,
                "credits_cents": credits,
                "net_revenue_cents": net,
                "by_kind_cents": {
                    str(kind_row["kind"]): int(kind_row["total_cents"])
                    for kind_row in source.get("by_kind", [])
                }
                or {kind: 0 for kind in CHARGE_KINDS},
                "maintenance_cents": entry.maintenance_cents,
                "maintenance_orders": entry.maintenance_orders,
                "downtime_days": two_decimals(Fraction(entry.downtime_seconds, DAY_SECONDS)),
                "depreciation_cents": depreciation,
                "writeoff_cents": row_writeoffs,
                "direct_cost_cents": direct_costs,
                "profit_cents": profit,
                "margin_percent": percent(Fraction(profit), Fraction(net)),
                "band": band(net, profit),
                "capital_cents": entry.capital_cents,
                "weighted_capital_cents": round_half_up(entry.weighted_capital),
                "annualised_return_on_capital_percent": (
                    None
                    if entry.weighted_capital <= 0
                    else two_decimals(
                        Fraction(profit * 365 * DAY_SECONDS, window_seconds)
                        * 100
                        / entry.weighted_capital
                    )
                ),
                "exposure_days": two_decimals(Fraction(exposure, DAY_SECONDS)),
                "booked_days": two_decimals(Fraction(booked, DAY_SECONDS)),
                "utilisation_percent": (None if utilisation is None else two_decimals(utilisation)),
                "net_revenue_per_available_day_cents": (
                    None if exposure <= 0 else two_decimals(Fraction(net * DAY_SECONDS, exposure))
                ),
                "profit_per_booked_day_cents": (
                    None if booked <= 0 else two_decimals(Fraction(profit * DAY_SECONDS, booked))
                ),
                "reasons": reasons,
                "_weighted_capital": entry.weighted_capital,
                "_exposure_seconds": exposure,
                "_booked_seconds": booked,
            }
        )

    total_net = sum(int(row["net_revenue_cents"]) for row in rows)
    total_profit = sum(int(row["profit_cents"]) for row in rows)
    total_capital = sum(int(row["capital_cents"]) for row in rows)
    for row in rows:
        row["net_share_percent"] = percent(
            Fraction(int(row["net_revenue_cents"])), Fraction(total_net)
        )
        row["profit_share_percent"] = percent(
            Fraction(int(row["profit_cents"])), Fraction(total_profit)
        )
        row["capital_share_percent"] = percent(
            Fraction(int(row["capital_cents"])), Fraction(total_capital)
        )

    ranked = sorted(
        rows,
        key=lambda row: (
            -int(row["profit_cents"]),
            -int(row["net_revenue_cents"]),
            str(row["category_code"]),
        ),
    )
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position
    return ranked


def totals(
    rows: list[dict[str, Any]],
    buckets: dict[str, Category],
    *,
    charge_count: int,
    rental_count: int,
    excluded: dict[str, int],
    writeoffs: int,
    writeoff_count: int,
    window_seconds: int,
) -> dict[str, Any]:
    """Fleet totals over every ranked row, unattributed included."""
    total_net = sum(int(row["net_revenue_cents"]) for row in rows)
    total_profit = sum(int(row["profit_cents"]) for row in rows)
    total_capital = sum(int(row["capital_cents"]) for row in rows)
    weighted_total = sum((row["_weighted_capital"] for row in rows), Fraction(0))
    exposure_total = sum(int(row["_exposure_seconds"]) for row in rows)
    booked_total = sum(int(row["_booked_seconds"]) for row in rows)
    return {
        "category_count": len([code for code in buckets if code != UNATTRIBUTED]),
        "asset_count": sum(int(row["asset_count"]) for row in rows),
        "charge_count": charge_count,
        "rental_count": rental_count,
        "gross_revenue_cents": sum(int(row["gross_revenue_cents"]) for row in rows),
        "credits_cents": sum(int(row["credits_cents"]) for row in rows),
        "net_revenue_cents": total_net,
        "maintenance_cents": sum(int(row["maintenance_cents"]) for row in rows),
        "maintenance_orders": sum(int(row["maintenance_orders"]) for row in rows),
        "depreciation_cents": sum(int(row["depreciation_cents"]) for row in rows),
        "writeoff_cents": writeoffs,
        "writeoff_count": writeoff_count,
        "direct_cost_cents": sum(int(row["direct_cost_cents"]) for row in rows),
        "profit_cents": total_profit,
        "margin_percent": percent(Fraction(total_profit), Fraction(total_net)),
        "band": band(total_net, total_profit),
        "capital_cents": total_capital,
        "weighted_capital_cents": round_half_up(weighted_total),
        "annualised_return_on_capital_percent": (
            None
            if weighted_total <= 0
            else two_decimals(
                Fraction(total_profit * 365 * DAY_SECONDS, window_seconds) * 100 / weighted_total
            )
        ),
        "exposure_days": two_decimals(Fraction(exposure_total, DAY_SECONDS)),
        "booked_days": two_decimals(Fraction(booked_total, DAY_SECONDS)),
        "utilisation_percent": (
            None
            if exposure_total <= 0
            else two_decimals(Fraction(booked_total * 100, exposure_total))
        ),
        "profitable_category_count": sum(
            1
            for row in rows
            if row["category_code"] != UNATTRIBUTED and int(row["profit_cents"]) > 0
        ),
        "loss_making_category_count": sum(
            1
            for row in rows
            if row["category_code"] != UNATTRIBUTED and int(row["profit_cents"]) < 0
        ),
        **excluded,
    }
