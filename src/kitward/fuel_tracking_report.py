"""Report shaping for fuel purchases and consumption.

The purchase register and window assembly live in ``fuel_tracking``;
this module turns one asset's meter movement and purchase totals
into its report row, and the rows into fleet totals. Litres are
millilitres divided by a thousand, exact to three decimal places
because the stored figure is whole millilitres. Rates per meter
hour are ``None`` when the meter did not move, never zero: dividing
by no hours would claim the asset used no fuel per hour when in
fact nothing was measured.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

__all__ = ["code", "litres", "per_hour", "report_row", "totals"]


def litres(millilitres: int) -> float:
    """Whole millilitres as litres, exact to three decimal places."""
    return float((Decimal(millilitres) / Decimal(1000)).quantize(Decimal("0.001")))


def per_hour(numerator: int, hours: int, places: str) -> float | None:
    if hours <= 0:
        return None
    value = (Decimal(numerator) / Decimal(hours)).quantize(Decimal(places), rounding=ROUND_HALF_UP)
    return float(value)


def code(hours: dict[int, dict[str, Any]], codes: dict[int, str], asset_id: int) -> str:
    if asset_id in hours:
        return str(hours[asset_id]["asset_code"])
    return codes.get(asset_id, "")


def report_row(
    movement: dict[str, Any] | None,
    purchase: dict[str, int],
    purchase_code: str | None,
    threshold: int | None,
) -> dict[str, Any]:
    hours_used = int(movement["hours_used"]) if movement is not None else 0
    added = int(movement["fuel_added_millilitres"]) if movement is not None else 0
    bought_ml = purchase["millilitres"]
    bought_cost = purchase["cost_cents"]
    estimated = None
    if bought_ml > 0:
        estimated = int(
            (Decimal(added * bought_cost) / Decimal(bought_ml)).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
    anomalies: list[dict[str, Any]] = []
    if added > 0 and hours_used == 0:
        anomalies.append({"kind": "fuel_without_hours", "millilitres": added})
    if bought_ml > 0 and added == 0:
        anomalies.append({"kind": "purchases_without_additions", "millilitres": bought_ml})
    if added > 0 and bought_ml == 0:
        anomalies.append({"kind": "additions_without_purchases", "millilitres": added})
    if threshold is not None and hours_used > 0 and added > threshold * hours_used:
        anomalies.append(
            {
                "kind": "consumption_over_threshold",
                "millilitres_per_meter_hour": per_hour(added, hours_used, "0.01"),
                "max_millilitres_per_hour": threshold,
            }
        )
    if movement is not None:
        for anomaly in movement["clock_anomalies"]:
            anomalies.append({"kind": "exceeds_elapsed", **anomaly})
        if hours_used > 0 and int(movement["readings_without_fuel_figure"]) > 0:
            anomalies.append(
                {
                    "kind": "missing_fuel_figures",
                    "readings": int(movement["readings_without_fuel_figure"]),
                }
            )
    return {
        "asset_code": movement["asset_code"] if movement is not None else purchase_code,
        "asset_status": movement["asset_status"] if movement is not None else None,
        "depot_code": movement["depot_code"] if movement is not None else None,
        "opening_meter_hours": movement["opening_meter_hours"] if movement else None,
        "closing_meter_hours": movement["closing_meter_hours"] if movement else None,
        "hours_used": hours_used,
        "fuel_added_millilitres": added,
        "fuel_added_litres": litres(added),
        "fuel_readings": int(movement["fuel_readings"]) if movement is not None else 0,
        "millilitres_per_meter_hour": per_hour(added, hours_used, "0.01"),
        "litres_per_meter_hour": per_hour(added, hours_used * 1000, "0.00001"),
        "purchase_count": purchase["count"],
        "purchased_millilitres": bought_ml,
        "purchased_litres": litres(bought_ml),
        "purchase_cost_cents": bought_cost,
        "average_cost_per_litre_cents": per_hour(bought_cost * 1000, bought_ml, "0.01"),
        "estimated_consumption_cost_cents": estimated,
        "cost_per_meter_hour_cents": (
            per_hour(estimated, hours_used, "0.01") if estimated is not None else None
        ),
        "anomalies": anomalies,
    }


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    hours_used = sum(int(row["hours_used"]) for row in rows)
    added = sum(int(row["fuel_added_millilitres"]) for row in rows)
    bought_ml = sum(int(row["purchased_millilitres"]) for row in rows)
    bought_cost = sum(int(row["purchase_cost_cents"]) for row in rows)
    estimated = [row["estimated_consumption_cost_cents"] for row in rows]
    return {
        "hours_used": hours_used,
        "fuel_added_millilitres": added,
        "fuel_added_litres": litres(added),
        "millilitres_per_meter_hour": per_hour(added, hours_used, "0.01"),
        "litres_per_meter_hour": per_hour(added, hours_used * 1000, "0.00001"),
        "purchase_count": sum(int(row["purchase_count"]) for row in rows),
        "purchased_millilitres": bought_ml,
        "purchased_litres": litres(bought_ml),
        "purchase_cost_cents": bought_cost,
        "average_cost_per_litre_cents": per_hour(bought_cost * 1000, bought_ml, "0.01"),
        "estimated_consumption_cost_cents": (
            sum(int(value) for value in estimated if value is not None)
            if any(value is not None for value in estimated)
            else None
        ),
    }
