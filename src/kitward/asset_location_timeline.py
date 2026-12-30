"""Asset location timeline construction.

Split from kitward.asset_location_history at the timeline seam: stay
folding, movement list and current-location pick over the loaded
registers. The initial-depot judgement and inconsistency checks live
in kitward.asset_location_timeline_checks and are re-exported here.
The public history functions stay in kitward.asset_location_history.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_location_timeline_checks import depot_at, inconsistencies, initial_depot
from kitward.errors import ValidationError
from kitward.timeparse import format_instant, parse_instant

__all__ = [
    "MOVEMENT_RANK",
    "current",
    "depot_at",
    "inconsistencies",
    "initial_depot",
    "movements",
    "stays",
]

MOVEMENT_RANK = {
    "registered": 0,
    "transfer_arrived": 1,
    "returned": 2,
    "collected": 3,
    "delivered": 4,
    "checked_out": 5,
    "transfer_departed": 6,
    "transfer_planned": 7,
    "transfer_cancelled": 8,
}


def stays(data: dict[str, Any], initial: str, as_of: datetime) -> list[dict[str, Any]]:
    asset = data["asset"]
    registered = parse_instant(str(asset["created_at"]))
    delivery_address: dict[int, str] = {}
    for delivery in data["deliveries"]:
        if delivery["kind"] == "delivery":
            delivery_address[int(delivery["rental_id"])] = str(delivery["address"])
    rental_spans = [
        (
            parse_instant(str(r["checked_out_at"])),
            parse_instant(str(r["returned_at"])) if r["returned_at"] is not None else None,
            r,
        )
        for r in data["rentals"]
    ]
    transfer_spans = [
        (
            parse_instant(str(t["starts_at"])),
            parse_instant(str(t["ends_at"])) if t["status"] == "received" else None,
            t,
        )
        for t in data["transfers"]
        if t["status"] in ("received", "in_transit")
    ]
    points = {registered}
    for start, end, _row in (*rental_spans, *transfer_spans):
        if start > registered:
            points.add(start)
        if end is not None and end > registered:
            points.add(end)
    ordered = sorted(points)

    def state_at(moment: datetime) -> dict[str, Any]:
        for start, end, rental in rental_spans:
            if start <= moment and (end is None or moment < end):
                return {
                    "state": "with_customer",
                    "depot_code": None,
                    "customer_code": rental["customer_code"],
                    "rental_id": int(rental["id"]),
                    "transfer_id": None,
                    "from_depot_code": None,
                    "to_depot_code": None,
                    "address": delivery_address.get(int(rental["id"])),
                }
        for start, end, transfer in transfer_spans:
            if start <= moment and (end is None or moment < end):
                return {
                    "state": "in_transit",
                    "depot_code": None,
                    "customer_code": None,
                    "rental_id": None,
                    "transfer_id": int(transfer["id"]),
                    "from_depot_code": transfer["from_depot_code"],
                    "to_depot_code": transfer["to_depot_code"],
                    "address": None,
                }
        return {
            "state": "at_depot",
            "depot_code": depot_at(data, initial, moment),
            "customer_code": None,
            "rental_id": None,
            "transfer_id": None,
            "from_depot_code": None,
            "to_depot_code": None,
            "address": None,
        }

    result: list[dict[str, Any]] = []
    for index, start in enumerate(ordered):
        end = ordered[index + 1] if index + 1 < len(ordered) else None
        identity = state_at(start)
        if result and all(result[-1][key] == identity[key] for key in identity):
            result[-1]["ends_at"] = format_instant(end) if end is not None else None
            continue
        result.append(
            {
                **identity,
                "starts_at": format_instant(start),
                "ends_at": format_instant(end) if end is not None else None,
            }
        )
    for stay in result:
        start = parse_instant(str(stay["starts_at"]))
        end = parse_instant(str(stay["ends_at"])) if stay["ends_at"] is not None else None
        clipped_end = as_of if end is None else min(end, as_of)
        stay["seconds"] = max(0, int((clipped_end - start).total_seconds()))
        stay["ongoing"] = start <= as_of and (end is None or as_of < end)
    return result


def movements(data: dict[str, Any], initial: str) -> list[dict[str, Any]]:
    asset = data["asset"]
    result: list[dict[str, Any]] = [
        {
            "at": asset["created_at"],
            "kind": "registered",
            "depot_code": initial,
            "customer_code": None,
            "rental_id": None,
            "transfer_id": None,
            "address": None,
        }
    ]
    for rental in data["rentals"]:
        result.append(
            {
                "at": rental["checked_out_at"],
                "kind": "checked_out",
                "depot_code": None,
                "customer_code": rental["customer_code"],
                "rental_id": int(rental["id"]),
                "transfer_id": None,
                "address": None,
            }
        )
        if rental["returned_at"] is not None:
            result.append(
                {
                    "at": rental["returned_at"],
                    "kind": "returned",
                    "depot_code": depot_at(
                        data, initial, parse_instant(str(rental["returned_at"]))
                    ),
                    "customer_code": rental["customer_code"],
                    "rental_id": int(rental["id"]),
                    "transfer_id": None,
                    "address": None,
                }
            )
    for delivery in data["deliveries"]:
        result.append(
            {
                "at": delivery["completed_at"] or delivery["scheduled_at"],
                "kind": "delivered" if delivery["kind"] == "delivery" else "collected",
                "depot_code": None,
                "customer_code": None,
                "rental_id": int(delivery["rental_id"]),
                "transfer_id": None,
                "address": delivery["address"],
            }
        )
    for transfer in data["transfers"]:
        base = {
            "depot_code": None,
            "customer_code": None,
            "rental_id": None,
            "transfer_id": int(transfer["id"]),
            "address": None,
            "from_depot_code": transfer["from_depot_code"],
            "to_depot_code": transfer["to_depot_code"],
        }
        if transfer["status"] in ("received", "in_transit"):
            result.append({**base, "at": transfer["starts_at"], "kind": "transfer_departed"})
        if transfer["status"] == "received":
            result.append(
                {
                    **base,
                    "at": transfer["ends_at"],
                    "kind": "transfer_arrived",
                    "depot_code": transfer["to_depot_code"],
                }
            )
        if transfer["status"] in ("planned", "cancelled"):
            result.append(
                {
                    **base,
                    "at": transfer["starts_at"],
                    "kind": f"transfer_{transfer['status']}",
                }
            )
    result.sort(
        key=lambda m: (
            str(m["at"]),
            MOVEMENT_RANK[str(m["kind"])],
            int(m["transfer_id"] or m["rental_id"] or 0),
        )
    )
    return result


def current(
    stay_list: list[dict[str, Any]], registered: datetime, as_of: datetime
) -> dict[str, Any]:
    if as_of < registered:
        return {
            "state": "not_registered",
            "depot_code": None,
            "customer_code": None,
            "rental_id": None,
            "transfer_id": None,
            "from_depot_code": None,
            "to_depot_code": None,
            "address": None,
            "since": None,
        }
    for stay in stay_list:
        if stay["ongoing"]:
            return {
                "state": stay["state"],
                "depot_code": stay["depot_code"],
                "customer_code": stay["customer_code"],
                "rental_id": stay["rental_id"],
                "transfer_id": stay["transfer_id"],
                "from_depot_code": stay["from_depot_code"],
                "to_depot_code": stay["to_depot_code"],
                "address": stay["address"],
                "since": stay["starts_at"],
            }
    # as_of past every closed stay cannot happen (the final stay is
    # open-ended), but never guess if direct writes broke that shape.
    raise ValidationError("location cannot be determined at as_of", code="bad_time")
