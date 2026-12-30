"""Delivery route sheets: one day's driving, grouped into stops.

:func:`deliveries.delivery_manifest` answers "what jobs exist today";
this module answers the driver's question, "where do I go, in what
order". Only jobs still to run (``scheduled`` or ``en_route``) make the
sheet: a done, failed or cancelled job is counted under
``excluded_by_status`` so the sheet reconciles with the manifest, but
nobody drives to it.

Jobs for the same customer at the same address collapse into one stop,
because that is one visit even when it carries a morning delivery and
an afternoon collection. Stops are ordered by their earliest job, then
customer code and address, so the order is deterministic for a given
diary; jobs inside a stop keep scheduled order. This is diary order,
not geographic optimisation -- Kitward holds no coordinates, and the
sheet does not pretend otherwise.

A rental's equipment may be homed at several depots. A job is
attributed to the home depot of the rental's first asset (lowest asset
id) for filtering, and the stop still lists every depot involved plus
a ``mixed_depot`` flag, so a cross-depot load is visible rather than
silently assigned. Fees are the scheduled fees as booked; failed and
cancelled jobs never reach the sheet, so no reversal arithmetic is
needed here.

Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date as calendar_date
from datetime import datetime
from typing import Any

from kitward.deliveries import DELIVERY_STATUSES
from kitward.errors import NotFoundError, ValidationError
from kitward.money import format_money
from kitward.store import Store
from kitward.timeparse import day_window as _day_window
from kitward.timeparse import parse_date
from kitward.validation import require_code

_ACTIVE_STATUSES = ("scheduled", "en_route")
_TERMINAL_STATUSES = tuple(s for s in DELIVERY_STATUSES if s not in _ACTIVE_STATUSES)
_SHEET_WIDTH = 72


def _require_day(value: calendar_date | str) -> calendar_date:
    """A calendar day, as a ``date`` or ``YYYY-MM-DD`` text; never a datetime."""
    if isinstance(value, str):
        return parse_date(value, field="on_date")
    if isinstance(value, datetime) or not isinstance(value, calendar_date):
        raise ValidationError("on_date must be a date like 2026-01-05", code="bad_date")
    return value


def _checked_depot(store: Store, depot_code: str | None) -> str | None:
    if depot_code is None:
        return None
    cleaned = require_code(depot_code, field="depot_code")
    row = store.fetch_one("SELECT code FROM depots WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no depot with code {cleaned!r}", code="depot_not_found")
    return cleaned


def _day_jobs(store: Store, day_start: str, day_end: str) -> list[dict[str, Any]]:
    """Every job scheduled that day, with customer and rental facts."""
    return store.fetch_all(
        "SELECT d.id AS delivery_id, d.rental_id, d.kind, d.status, d.address, "
        "d.scheduled_at, d.fee_cents, d.note, rt.reservation_id, rt.due_at, "
        "c.code AS customer_code, c.name AS customer_name, c.contact AS customer_contact "
        "FROM deliveries d "
        "JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservations r ON r.id = rt.reservation_id "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE d.scheduled_at >= ? AND d.scheduled_at < ? "
        "ORDER BY d.scheduled_at, d.id",
        (day_start, day_end),
    )


def _rental_assets(store: Store, day_start: str, day_end: str) -> dict[int, list[dict[str, Any]]]:
    """Assets per rental for the day's jobs, one set-based query.

    Lines come back in asset-id order, so the first line is the asset
    whose home depot the job is attributed to.
    """
    rows = store.fetch_all(
        "SELECT rt.id AS rental_id, a.code AS asset_code, a.name AS asset_name, "
        "dp.code AS depot_code "
        "FROM deliveries d "
        "JOIN rentals rt ON rt.id = d.rental_id "
        "JOIN reservation_lines rl ON rl.reservation_id = rt.reservation_id "
        "JOIN assets a ON a.id = rl.asset_id "
        "JOIN depots dp ON dp.id = a.depot_id "
        "WHERE d.scheduled_at >= ? AND d.scheduled_at < ? "
        "GROUP BY rt.id, a.id "
        "ORDER BY rt.id, a.id",
        (day_start, day_end),
    )
    by_rental: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        by_rental.setdefault(int(row["rental_id"]), []).append(row)
    return by_rental


def _job_entry(job: dict[str, Any], assets: list[dict[str, Any]]) -> dict[str, Any]:
    depot_codes = sorted({str(asset["depot_code"]) for asset in assets})
    return {
        "delivery_id": int(job["delivery_id"]),
        "rental_id": int(job["rental_id"]),
        "kind": str(job["kind"]),
        "status": str(job["status"]),
        "scheduled_at": str(job["scheduled_at"]),
        "time": str(job["scheduled_at"])[11:16],
        "address": str(job["address"]),
        "fee_cents": int(job["fee_cents"]),
        "note": str(job["note"]),
        "due_at": str(job["due_at"]),
        "asset_codes": [str(asset["asset_code"]) for asset in assets],
        "depot_code": str(assets[0]["depot_code"]) if assets else None,
        "depot_codes": depot_codes,
        "mixed_depot": len(depot_codes) > 1,
    }


def route_for_day(
    store: Store,
    on_date: calendar_date | str,
    depot_code: str | None = None,
) -> dict[str, Any]:
    """One UTC day's route sheet: ordered stops, jobs and exact fees.

    ``depot_code`` keeps only jobs attributed to that depot (see the
    module docstring for the attribution rule); an unknown depot is
    refused rather than read as a quiet day. Terminal jobs are excluded
    from the stops and counted in ``excluded_by_status`` under the same
    depot filter, so the sheet reconciles with the day's manifest.
    """
    day = _require_day(on_date)
    depot = _checked_depot(store, depot_code)
    day_start, day_end = _day_window(day)
    assets_by_rental = _rental_assets(store, day_start, day_end)

    excluded = {status: 0 for status in _TERMINAL_STATUSES}
    stops_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for job in _day_jobs(store, day_start, day_end):
        entry = _job_entry(job, assets_by_rental.get(int(job["rental_id"]), []))
        if depot is not None and entry["depot_code"] != depot:
            continue
        if entry["status"] not in _ACTIVE_STATUSES:
            excluded[entry["status"]] += 1
            continue
        key = (str(job["customer_code"]), entry["address"])
        stop = stops_by_key.get(key)
        if stop is None:
            stop = {
                "customer_code": str(job["customer_code"]),
                "customer_name": str(job["customer_name"]),
                "customer_contact": str(job["customer_contact"]),
                "address": entry["address"],
                "jobs": [],
            }
            stops_by_key[key] = stop
        stop["jobs"].append(entry)

    stops = sorted(
        stops_by_key.values(),
        key=lambda stop: (
            stop["jobs"][0]["scheduled_at"],
            stop["customer_code"],
            stop["address"],
        ),
    )
    for sequence, stop in enumerate(stops, start=1):
        jobs: list[dict[str, Any]] = stop["jobs"]
        stop["sequence"] = sequence
        stop["first_scheduled_at"] = jobs[0]["scheduled_at"]
        stop["last_scheduled_at"] = jobs[-1]["scheduled_at"]
        stop["job_count"] = len(jobs)
        stop["delivery_count"] = sum(1 for job in jobs if job["kind"] == "delivery")
        stop["collection_count"] = sum(1 for job in jobs if job["kind"] == "collection")
        stop["fee_cents"] = sum(int(job["fee_cents"]) for job in jobs)
        stop["depot_codes"] = sorted({code for job in jobs for code in job["depot_codes"]})
        stop["mixed_depot"] = len(stop["depot_codes"]) > 1

    all_jobs = [job for stop in stops for job in stop["jobs"]]
    by_status = {status: 0 for status in _ACTIVE_STATUSES}
    for job in all_jobs:
        by_status[job["status"]] += 1
    return {
        "date": day.isoformat(),
        "depot_code": depot,
        "stops": stops,
        "stop_count": len(stops),
        "job_count": len(all_jobs),
        "delivery_count": sum(1 for job in all_jobs if job["kind"] == "delivery"),
        "collection_count": sum(1 for job in all_jobs if job["kind"] == "collection"),
        "total_fee_cents": sum(int(job["fee_cents"]) for job in all_jobs),
        "by_status": by_status,
        "excluded_by_status": excluded,
        "first_scheduled_at": min((job["scheduled_at"] for job in all_jobs), default=None),
        "last_scheduled_at": max((job["scheduled_at"] for job in all_jobs), default=None),
    }


def _clean(value: object) -> str:
    """Flatten stored text to one printable line."""
    text = "".join(char if char.isprintable() else " " for char in str(value))
    return " ".join(text.split())


def _checked_route(route: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(route, Mapping) or not isinstance(route.get("stops"), list):
        raise ValidationError("route must come from route_for_day", code="bad_route")
    for key in ("date", "stop_count", "job_count", "total_fee_cents"):
        if key not in route:
            raise ValidationError("route must come from route_for_day", code="bad_route")
    return dict(route)


def render_route_sheet(route: Mapping[str, Any]) -> str:
    """Render a route from :func:`route_for_day` as a fixed-width sheet.

    The layout is deterministic: the same route always renders
    byte-for-byte the same text, money right-aligned, one block per
    stop in driving order.
    """
    route = _checked_route(route)
    lines = [
        "ROUTE SHEET",
        f"Date: {route['date']}",
        f"Depot: {route['depot_code'] or 'all depots'}",
        f"Stops: {route['stop_count']}  Jobs: {route['job_count']}  "
        f"Deliveries: {route['delivery_count']}  "
        f"Collections: {route['collection_count']}",
        "",
    ]
    if not route["stops"]:
        lines.append("No stops.")
    for stop in route["stops"]:
        lines.append("-" * _SHEET_WIDTH)
        heading = (
            f"Stop {stop['sequence']}  {stop['jobs'][0]['time']}  "
            f"{_clean(stop['customer_name'])} ({stop['customer_code']})"
        )
        lines.append(heading[:_SHEET_WIDTH])
        lines.append(f"  {_clean(stop['address'])}")
        if stop["customer_contact"]:
            lines.append(f"  Contact: {_clean(stop['customer_contact'])}")
        depots = ", ".join(stop["depot_codes"]) or "no depot"
        if stop["mixed_depot"]:
            depots = f"{depots} (mixed)"
        lines.append(f"  Depots: {depots}")
        for job in stop["jobs"]:
            label = (
                f"  {job['time']}  {job['kind']:<10}  rental {job['rental_id']}  "
                f"{', '.join(job['asset_codes'])}"
            )
            fee = format_money(int(job["fee_cents"]))
            lines.append(f"{label[: _SHEET_WIDTH - len(fee) - 1]:<{_SHEET_WIDTH - len(fee)}}{fee}")
            if job["status"] == "en_route":
                lines.append("         en route")
            if job["note"]:
                lines.append(f"         Note: {_clean(job['note'])}")
        subtotal = format_money(int(stop["fee_cents"]))
        lines.append(f"{'  Stop fees':<{_SHEET_WIDTH - len(subtotal)}}{subtotal}")
    lines.append("-" * _SHEET_WIDTH)
    total = format_money(int(route["total_fee_cents"]))
    lines.append(f"{'Total fees':<{_SHEET_WIDTH - len(total)}}{total}")
    return "\n".join(lines) + "\n"
