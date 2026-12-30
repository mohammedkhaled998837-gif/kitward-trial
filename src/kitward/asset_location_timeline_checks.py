"""Asset location timeline judgement and inconsistency checks.

Split from kitward.asset_location_timeline at the judgement seam: the
initial-depot judgement, home-depot lookup at an instant, and the
inconsistency checks over the loaded registers. Stay folding, the
movement list and the current-location pick stay in
kitward.asset_location_timeline.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.timeparse import parse_instant


def initial_depot(data: dict[str, Any]) -> tuple[str, str]:
    moving = [t for t in data["transfers"] if t["status"] in ("received", "in_transit")]
    if moving:
        first = moving[0]
        basis = (
            "first_received_transfer_origin"
            if first["status"] == "received"
            else "in_transit_transfer_origin"
        )
        return str(first["from_depot_code"]), basis
    return str(data["asset"]["depot_code"]), "register_depot_no_moving_transfer"


def depot_at(data: dict[str, Any], initial: str, moment: datetime) -> str:
    """Home depot at an instant: initial, moved by each received transfer."""
    depot = initial
    received = [t for t in data["transfers"] if t["status"] == "received"]
    received.sort(key=lambda t: (str(t["ends_at"]), int(t["id"])))
    for transfer in received:
        if parse_instant(str(transfer["ends_at"])) <= moment:
            depot = str(transfer["to_depot_code"])
    return depot


def inconsistencies(data: dict[str, Any], initial: str) -> list[dict[str, Any]]:
    asset = data["asset"]
    registered = parse_instant(str(asset["created_at"]))
    found: list[dict[str, Any]] = []

    def note(code: str, detail: str) -> None:
        found.append({"code": code, "detail": detail})

    depot = initial
    received = [t for t in data["transfers"] if t["status"] == "received"]
    received.sort(key=lambda t: (str(t["starts_at"]), int(t["id"])))
    for transfer in received:
        if str(transfer["from_depot_code"]) != depot:
            note(
                "transfer_chain_break",
                f"transfer {transfer['id']} leaves {transfer['from_depot_code']} "
                f"but the asset was at {depot}",
            )
        depot = str(transfer["to_depot_code"])
    in_transit = [t for t in data["transfers"] if t["status"] == "in_transit"]
    if len(in_transit) > 1:
        note("multiple_in_transit", f"{len(in_transit)} transfers are in transit at once")
    expected_register = str(in_transit[0]["from_depot_code"]) if in_transit else depot
    if str(asset["depot_code"]) != expected_register:
        note(
            "register_depot_mismatch",
            f"register depot is {asset['depot_code']} but the transfer "
            f"chain puts the asset at {expected_register}",
        )
    intervals: list[tuple[datetime, datetime | None, str]] = []
    for rental in data["rentals"]:
        start = parse_instant(str(rental["checked_out_at"]))
        end = (
            parse_instant(str(rental["returned_at"])) if rental["returned_at"] is not None else None
        )
        if start < registered:
            note("rental_before_registration", f"rental {rental['id']} predates registration")
        if end is not None and end < start:
            note("return_before_checkout", f"rental {rental['id']} returns before checkout")
        intervals.append((start, end, f"rental {rental['id']}"))
    for transfer in data["transfers"]:
        if transfer["status"] not in ("received", "in_transit"):
            continue
        start = parse_instant(str(transfer["starts_at"]))
        end = parse_instant(str(transfer["ends_at"])) if transfer["status"] == "received" else None
        if start < registered:
            note(
                "transfer_before_registration",
                f"transfer {transfer['id']} predates registration",
            )
        intervals.append((start, end, f"transfer {transfer['id']}"))
    intervals.sort(key=lambda item: item[0])
    for index, (_start, end, label) in enumerate(intervals):
        for other_start, _other_end, other_label in intervals[index + 1 :]:
            if end is None or other_start < end:
                note("overlapping_movements", f"{label} overlaps {other_label}")
            break
    return found
