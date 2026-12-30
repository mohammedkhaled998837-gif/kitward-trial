"""Asset location history: where an asset has been, and where it is.

An asset's whereabouts are implied by three registers rather than
stored directly: the asset row names its home depot, rentals take it
out to a customer, and transfers move it between depots. This module
folds those into one exact timeline of stays (at a depot, with a
customer, in transit) plus the movements between them.

Honest limits, stated rather than papered over:

- Transfers store a scheduled window, not dispatch/receipt instants,
  so a received transfer is in transit over its window and arrives at
  the window end; an in-transit transfer has departed at its window
  start and stays in transit until it is received, with the window
  end reported as the expected arrival. Planned and cancelled
  transfers never move the asset and appear only as movements.
- A rental's location is the customer; the address is the completed
  delivery's address when one is recorded, otherwise ``None`` — the
  register does not invent a site.
- The depot an asset started at is not stored either. It is the
  origin of its earliest moving transfer (received or in transit),
  or its register depot when it has never moved; ``initial_depot_basis``
  says which. The received-transfer chain is checked against the
  register depot and any break (only possible through direct writes)
  is surfaced in ``inconsistencies``, never silently repaired.
- Overlapping rentals/transfers (direct writes only) follow the
  priority with-customer over in-transit over at-depot, and the
  overlap is reported as an inconsistency.

Stays are half-open: at a return/arrival instant the asset is
already back. Durations are exact seconds clipped at ``as_of``.
The history is read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_location_data import _load
from kitward.asset_location_timeline import current as _current
from kitward.asset_location_timeline import inconsistencies as _inconsistencies
from kitward.asset_location_timeline import initial_depot as _initial_depot
from kitward.asset_location_timeline import movements as _movements
from kitward.asset_location_timeline import stays as _stays
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import guarded_moment as _moment

__all__ = ["asset_location_history", "location_at", "location_rows"]


def asset_location_history(
    store: Store, asset_code: str, *, as_of: datetime | str | None = None
) -> dict[str, Any]:
    """The asset's stays, movements and current location, exact seconds.

    ``as_of`` (default now, whole seconds only) judges the current
    location and clips stay durations; the recorded timeline itself
    is shown whole. An unknown asset is ``asset_not_found``, not an
    empty history.
    """
    moment = _moment(as_of, field="as_of")
    data = _load(store, asset_code)
    asset = data["asset"]
    initial, basis = _initial_depot(data)
    stays = _stays(data, initial, moment)
    inconsistencies = _inconsistencies(data, initial)
    seconds_at_depots: dict[str, int] = {}
    for stay in stays:
        if stay["state"] == "at_depot":
            code = str(stay["depot_code"])
            seconds_at_depots[code] = seconds_at_depots.get(code, 0) + int(stay["seconds"])
    transfers = data["transfers"]
    return {
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "status": asset["status"],
        "registered_at": asset["created_at"],
        "as_of": format_instant(moment),
        "initial_depot_code": initial,
        "initial_depot_basis": basis,
        "register_depot_code": asset["depot_code"],
        "current_location": _current(stays, parse_instant(str(asset["created_at"])), moment),
        "stays": stays,
        "movements": _movements(data, initial),
        "totals": {
            "seconds_at_depots": dict(sorted(seconds_at_depots.items())),
            "seconds_with_customers": sum(
                int(s["seconds"]) for s in stays if s["state"] == "with_customer"
            ),
            "seconds_in_transit": sum(
                int(s["seconds"]) for s in stays if s["state"] == "in_transit"
            ),
            "rental_count": len(data["rentals"]),
            "transfers_received": sum(1 for t in transfers if t["status"] == "received"),
            "transfers_in_transit": sum(1 for t in transfers if t["status"] == "in_transit"),
            "transfers_planned": sum(1 for t in transfers if t["status"] == "planned"),
            "transfers_cancelled": sum(1 for t in transfers if t["status"] == "cancelled"),
            "depots_stayed": len(seconds_at_depots),
        },
        "chain_consistent": not inconsistencies,
        "inconsistencies": inconsistencies,
    }


def location_at(store: Store, asset_code: str, at: datetime | str) -> dict[str, Any]:
    """Where the asset was at one instant, half-open stay rules.

    Before registration the answer is ``not_registered``; at the exact
    instant of a return or arrival the asset is already back.
    """
    moment = _moment(at, field="at")
    data = _load(store, asset_code)
    asset = data["asset"]
    initial, _basis = _initial_depot(data)
    stays = _stays(data, initial, moment)
    current = _current(stays, parse_instant(str(asset["created_at"])), moment)
    return {"asset_code": asset["code"], "at": format_instant(moment), **current}


def location_rows(history: dict[str, Any]) -> list[dict[str, Any]]:
    """Flat rows for CSV/table rendering, one per stay."""
    if not isinstance(history, dict) or not isinstance(history.get("stays"), list):
        raise ValidationError("history must come from asset_location_history", code="bad_history")
    return [
        {
            "asset_code": history.get("asset_code"),
            "state": stay["state"],
            "depot_code": stay["depot_code"],
            "customer_code": stay["customer_code"],
            "rental_id": stay["rental_id"],
            "transfer_id": stay["transfer_id"],
            "address": stay["address"],
            "starts_at": stay["starts_at"],
            "ends_at": stay["ends_at"],
            "seconds": stay["seconds"],
            "ongoing": stay["ongoing"],
        }
        for stay in history["stays"]
    ]
