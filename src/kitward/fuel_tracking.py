"""Fuel purchases and consumption per asset, from the meter log.

The meter log already records fuel *added* at a reading, in whole
millilitres, with ``None`` meaning no figure was taken. What it does
not record is what that fuel cost. This module adds the missing half:
a purchase register (audit markers on the asset, no schema change)
and a report that puts purchases beside additions and meter hours
over one half-open window.

Consumption is therefore stated honestly as fuel added, not fuel
burned: a tank filled in the window and burned after it counts here,
and fuel burned from a tank filled before the window does not. Over
windows long enough for tanks to turn over the two converge, and the
anomalies name the cases where they plainly have not -- additions
with no meter movement, purchases never added, additions with no
purchase behind them, and readings that gained more hours than the
clock allowed. Estimated consumption cost values the fuel added at
the window's average purchase price; with no purchases in the window
there is no price, so the estimate is ``None`` rather than invented.

Litres are millilitres divided by a thousand, exact to three decimal
places because the stored figure is whole millilitres. Rates per
meter hour are ``None`` when the meter did not move, never zero:
dividing by no hours would claim the asset used no fuel per hour
when in fact nothing was measured.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import markers, meter_log
from kitward.errors import ValidationError
from kitward.fuel_tracking_data import _PURCHASE_ACTION, _purchase_rows
from kitward.fuel_tracking_data import _readable as _readable
from kitward.fuel_tracking_hours import asset_hours as _asset_hours
from kitward.fuel_tracking_report import code as _code
from kitward.fuel_tracking_report import litres as _litres
from kitward.fuel_tracking_report import per_hour as _per_hour
from kitward.fuel_tracking_report import report_row as _report_row
from kitward.fuel_tracking_report import totals as _totals
from kitward.store import Store
from kitward.timeparse import format_instant, require_window
from kitward.validation import optional_text, require_actor, require_int

# One purchase is one delivery or one fill: a hundred thousand litres
# is already a tanker, and the cap keeps a pasted cents figure a typed
# refusal instead of a purchase nobody can sanity-check.
MAX_PURCHASE_MILLILITRES = 100_000_000
_ASSET_COLUMNS = (
    "a.id AS id, a.code AS code, a.status AS status, "
    "a.meter_hours AS meter_hours, d.code AS depot_code"
)

__all__ = [
    "MAX_FILL_MILLILITRES",
    "MAX_PURCHASE_MILLILITRES",
    "fuel_report",
    "list_purchases",
    "record_purchase",
]


def _window(starts_at: markers.Instant, ends_at: markers.Instant) -> tuple[datetime, datetime]:
    start = markers.stored_moment(starts_at, field="starts_at")
    end = markers.stored_moment(ends_at, field="ends_at")
    require_window(start, end, field="fuel window")
    return start, end


def record_purchase(
    store: Store,
    actor: str,
    asset_code: str,
    millilitres: int,
    total_cost_cents: int,
    at: markers.Instant | None = None,
    *,
    supplier: str = "",
    note: str = "",
) -> dict[str, Any]:
    """Record one fuel purchase for an asset, as an audit marker.

    The purchase is money spent on fuel for this asset, whether or
    not it has been poured in yet; the meter log remains the record
    of additions. Retired and lost assets take no purchases, matching
    the meter log. A zero cost is a real figure (fuel transferred
    from another depot, say) and is recorded as such.
    """
    actor = require_actor(actor)
    volume = require_int(
        millilitres, field="millilitres", minimum=1, maximum=MAX_PURCHASE_MILLILITRES
    )
    cost = markers.checked_cents(total_cost_cents, field="total_cost_cents")
    bought_at = markers.stored_moment(at, field="at")
    cleaned_supplier = optional_text(supplier, field="supplier")
    cleaned_note = optional_text(note, field="note")
    with store.transaction():
        asset = markers.asset_row(store, asset_code, columns=_ASSET_COLUMNS)
        if asset["status"] in ("retired", "lost"):
            raise ValidationError(
                f"asset {asset['code']!r} is {asset['status']} and takes no fuel purchases",
                code=f"asset_{asset['status']}",
            )
        detail = {
            "millilitres": volume,
            "total_cost_cents": cost,
            "bought_at": format_instant(bought_at),
            "supplier": cleaned_supplier,
            "note": cleaned_note,
        }
        markers.write_marker(store, actor, _PURCHASE_ACTION, "asset", int(asset["id"]), detail)
        row = store.fetch_one(
            "SELECT MAX(id) AS id FROM audit_log WHERE action = ? AND entity_id = ?",
            (_PURCHASE_ACTION, int(asset["id"])),
        )
    return {
        "id": int(row["id"]) if row is not None else 0,
        "asset_code": asset["code"],
        "depot_code": asset["depot_code"],
        "millilitres": volume,
        "litres": _litres(volume),
        "total_cost_cents": cost,
        "cost_per_litre_cents": _per_hour(cost * 1000, volume, "0.01"),
        "bought_at": format_instant(bought_at),
        "supplier": cleaned_supplier,
        "note": cleaned_note,
        "recorded_by": actor,
    }


def list_purchases(
    store: Store,
    starts_at: markers.Instant,
    ends_at: markers.Instant,
    asset_code: str | None = None,
) -> dict[str, Any]:
    """Purchases bought in ``[starts_at, ends_at)``, oldest first."""
    start, end = _window(starts_at, ends_at)
    asset_id = None
    if asset_code is not None:
        asset_id = int(markers.asset_row(store, asset_code, columns=_ASSET_COLUMNS)["id"])
    purchases, unreadable = _purchase_rows(store, start, end, asset_id)
    for purchase in purchases:
        purchase["litres"] = _litres(int(purchase["millilitres"]))
        purchase["cost_per_litre_cents"] = _per_hour(
            int(purchase["total_cost_cents"]) * 1000, int(purchase["millilitres"]), "0.01"
        )
        del purchase["asset_id"]
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "purchases": purchases,
        "count": len(purchases),
        "millilitres": sum(int(purchase["millilitres"]) for purchase in purchases),
        "total_cost_cents": sum(int(purchase["total_cost_cents"]) for purchase in purchases),
        "unreadable_records": unreadable,
    }


def fuel_report(
    store: Store,
    starts_at: markers.Instant,
    ends_at: markers.Instant,
    asset_code: str | None = None,
    *,
    max_millilitres_per_hour: int | None = None,
) -> dict[str, Any]:
    """Purchases, additions and consumption rates per asset, read-only.

    One row per asset with readings or purchases in the window (or
    the named asset, zero-filled). ``millilitres_per_meter_hour`` and
    ``litres_per_meter_hour`` divide fuel added by meter hours used.
    ``estimated_consumption_cost_cents`` values that fuel at the
    window's average purchase price, rounded half up to whole cents,
    and is ``None`` with no purchases to price it from. Anomalies are
    named per asset; ``max_millilitres_per_hour`` adds a
    ``consumption_over_threshold`` anomaly above that rate.
    """
    start, end = _window(starts_at, ends_at)
    threshold = (
        None
        if max_millilitres_per_hour is None
        else require_int(max_millilitres_per_hour, field="max_millilitres_per_hour", minimum=1)
    )
    named: dict[str, Any] | None = None
    asset_id = None
    if asset_code is not None:
        named = markers.asset_row(store, asset_code, columns=_ASSET_COLUMNS)
        asset_id = int(named["id"])
    hours = _asset_hours(store, start, end, asset_id)
    purchases, unreadable = _purchase_rows(store, start, end, asset_id)
    bought: dict[int, dict[str, int]] = {}
    for purchase in purchases:
        entry = bought.setdefault(
            int(purchase["asset_id"]), {"count": 0, "millilitres": 0, "cost_cents": 0}
        )
        entry["count"] += 1
        entry["millilitres"] += int(purchase["millilitres"])
        entry["cost_cents"] += int(purchase["total_cost_cents"])
    if (
        named is not None
        and asset_id is not None
        and asset_id not in hours
        and asset_id not in bought
    ):
        hours[asset_id] = {
            "asset_code": named["code"],
            "asset_status": named["status"],
            "depot_code": named["depot_code"],
            "opening_meter_hours": int(named["meter_hours"]),
            "closing_meter_hours": int(named["meter_hours"]),
            "hours_used": 0,
            "fuel_added_millilitres": 0,
            "fuel_readings": 0,
            "readings_without_fuel_figure": 0,
            "clock_anomalies": [],
        }
    codes = {int(purchase["asset_id"]): str(purchase["asset_code"]) for purchase in purchases}
    rows: list[dict[str, Any]] = []
    for key in sorted(set(hours) | set(bought), key=lambda item: _code(hours, codes, item)):
        movement = hours.get(key)
        purchase = bought.get(key, {"count": 0, "millilitres": 0, "cost_cents": 0})
        rows.append(_report_row(movement, purchase, codes.get(key), threshold))
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "assets": rows,
        "asset_count": len(rows),
        "totals": _totals(rows),
        "anomaly_count": sum(len(row["anomalies"]) for row in rows),
        "unreadable_records": unreadable,
    }


# The meter log's own cap, re-exported so callers validating a fill
# against both registers use one figure.
MAX_FILL_MILLILITRES = meter_log.MAX_FUEL_MILLILITRES
