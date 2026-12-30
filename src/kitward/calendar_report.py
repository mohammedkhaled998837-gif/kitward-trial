"""Availability calendars: when each asset is held, and when it is free.

A calendar answers the question the booking rules ask implicitly: which
parts of a window does an asset already owe to somebody? The holds are
exactly the ones that block a new window elsewhere in Kitward (see
:mod:`kitward.blocks`): ``confirmed`` and ``fulfilled`` reservations,
``scheduled`` and ``in_progress`` maintenance orders, and ``planned`` and
``in_transit`` transfers. Drafts, cancellations, expiries, finished
maintenance and received transfers hold nothing, so they never appear.

Windows are half-open ``[starts_at, ends_at)``: a hold ending at 09:00
and another starting at 09:00 leave no free instant between them, so the
two merge into one busy block (with both sources listed), while a hold
that only touches the report window at an endpoint is outside it. Holds
straddling either edge are clipped to the window in SQL. Busy seconds
are measured on the merged blocks, so overlapping holds on one asset —
which the booking rules should prevent — are never double counted.

Every report is read-only and set-based: one union query fetches the
holds for an asset, a depot or the whole fleet, and Python only merges
intervals and shapes rows. Instants may be aware datetimes or ISO-8601
text with an explicit offset, as in :mod:`kitward.reports`.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from typing import Any

from kitward.blocks import asset_by_code, depot_by_code
from kitward.calendar_report_holds import busy_rows as _busy_rows
from kitward.calendar_report_holds import fleet_assets as _fleet_assets
from kitward.calendar_report_holds import free_gaps as _free_gaps
from kitward.calendar_report_holds import merge as _merge
from kitward.calendar_report_holds import merged_by_asset as _merged_by_asset
from kitward.store import Store
from kitward.timeparse import aware_instant, format_instant, parse_instant, require_window
from kitward.trend_support import percent as _percent

Instant = datetime | str

__all__ = ["Instant", "asset_calendar", "depot_occupancy", "fleet_calendar"]

UTC = timezone.utc

# Assets in these states are not part of the rentable fleet, so depot and
# fleet occupancy leave them out of the denominator (and say how many).
_EXCLUDED_STATUSES = ("retired", "lost")


def _window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime, str, str]:
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    return start, end, format_instant(start), format_instant(end)


def _instant(value: Instant, *, field: str) -> datetime:
    return aware_instant(value, field=field, fractional="truncate")


def asset_calendar(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's busy blocks and free gaps inside the window.

    ``busy`` blocks are merged (see the module docstring) and clipped to
    the window; ``free`` is their exact complement, so busy and free
    seconds always sum to ``window_seconds``. An asset with no holds is
    free for the whole window. Retired and lost assets still get a
    calendar — their recorded holds are shown as recorded — with their
    ``status`` in the result for the reader to judge.
    """
    start, end, start_text, end_text = _window(starts_at, ends_at)
    asset = asset_by_code(store, asset_code)
    depot = store.fetch_one("SELECT code FROM depots WHERE id = ?", (asset["depot_id"],))
    rows = _busy_rows(store, start_text, end_text, asset_id=int(asset["id"]))
    busy = _merge(rows)
    free = _free_gaps(busy, start, end)
    window_seconds = int((end - start).total_seconds())
    busy_seconds = sum(int(block["seconds"]) for block in busy)
    return {
        "asset_code": asset["code"],
        "name": asset["name"],
        "depot_code": depot["code"] if depot else None,
        "status": asset["status"],
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "busy": busy,
        "free": free,
        "busy_seconds": busy_seconds,
        "free_seconds": window_seconds - busy_seconds,
        "busy_percent": _percent(busy_seconds, window_seconds),
        "busy_block_count": len(busy),
        "free_block_count": len(free),
    }


def _rentable(assets: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    rentable = [asset for asset in assets if asset["status"] not in _EXCLUDED_STATUSES]
    return rentable, len(assets) - len(rentable)


def _occupancy_days(
    assets: list[dict[str, Any]],
    merged: dict[int, list[dict[str, Any]]],
    start: datetime,
    end: datetime,
) -> list[dict[str, Any]]:
    """Per-UTC-day occupancy for a set of rentable assets.

    Each day row covers the part of that UTC day inside the window, so a
    window starting mid-day gives a short first row rather than claiming
    the whole day. ``busy_assets`` counts distinct assets held at any
    point in the day's segment; ``busy_seconds`` sums the merged busy
    time of those assets inside the segment, so an asset held twice in a
    day still counts once but contributes both stretches of time.
    """
    days: list[dict[str, Any]] = []
    day = datetime.combine(start.date(), time.min, tzinfo=UTC)
    while day < end:
        segment_start = max(day, start)
        segment_end = min(day + timedelta(days=1), end)
        busy_assets = 0
        busy_seconds = 0
        for asset in assets:
            asset_seconds = 0
            for block in merged.get(int(asset["asset_id"]), []):
                block_start = parse_instant(str(block["starts_at"]))
                block_end = parse_instant(str(block["ends_at"]))
                overlap_start = max(block_start, segment_start)
                overlap_end = min(block_end, segment_end)
                if overlap_end > overlap_start:
                    asset_seconds += int((overlap_end - overlap_start).total_seconds())
            if asset_seconds:
                busy_assets += 1
                busy_seconds += asset_seconds
        total = len(assets)
        days.append(
            {
                "date": day.date().isoformat(),
                "starts_at": format_instant(segment_start),
                "ends_at": format_instant(segment_end),
                "total_assets": total,
                "busy_assets": busy_assets,
                "free_assets": total - busy_assets,
                "occupancy_percent": _percent(busy_assets, total),
                "busy_seconds": busy_seconds,
            }
        )
        day += timedelta(days=1)
    return days


def depot_occupancy(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's occupancy for each UTC day the window touches.

    The denominator is the depot's rentable fleet: retired and lost
    assets are excluded and reported as ``excluded_assets``, since they
    can never be offered. An asset counts towards the depot it currently
    sits at, whatever depot a past transfer moved it from. A depot with
    no rentable assets reports ``occupancy_percent`` as ``None``.
    """
    start, end, start_text, end_text = _window(starts_at, ends_at)
    depot = depot_by_code(store, depot_code, field="depot_code")
    assets, excluded = _rentable(_fleet_assets(store, depot_id=int(depot["id"])))
    merged = _merged_by_asset(_busy_rows(store, start_text, end_text, depot_id=int(depot["id"])))
    return {
        "depot_code": depot["code"],
        "starts_at": start_text,
        "ends_at": end_text,
        "total_assets": len(assets),
        "excluded_assets": excluded,
        "days": _occupancy_days(assets, merged, start, end),
    }


def _summary(
    assets: list[dict[str, Any]],
    merged: dict[int, list[dict[str, Any]]],
    window_seconds: int,
) -> dict[str, Any]:
    """Whole-window occupancy totals for a set of rentable assets."""
    busy_assets = 0
    busy_seconds = 0
    for asset in assets:
        blocks = merged.get(int(asset["asset_id"]), [])
        if blocks:
            busy_assets += 1
            busy_seconds += sum(int(block["seconds"]) for block in blocks)
    total = len(assets)
    return {
        "total_assets": total,
        "busy_assets": busy_assets,
        "free_assets": total - busy_assets,
        "busy_seconds": busy_seconds,
        "utilization_percent": _percent(busy_seconds, total * window_seconds),
    }


def fleet_calendar(store: Store, starts_at: Instant, ends_at: Instant) -> dict[str, Any]:
    """Fleet-wide calendar summary: totals, per-depot rows and per-day rows.

    ``busy_assets`` counts distinct rentable assets held at any point in
    the window; ``utilization_percent`` is merged busy asset-seconds over
    rentable asset-seconds in the window. Depot rows cover every depot
    that has assets, retired and lost excluded as in
    :func:`depot_occupancy`, and sum back to the fleet totals. The day
    rows are the fleet-wide version of the depot day rows.
    """
    start, end, start_text, end_text = _window(starts_at, ends_at)
    window_seconds = int((end - start).total_seconds())
    all_assets = _fleet_assets(store)
    assets, excluded = _rentable(all_assets)
    merged = _merged_by_asset(_busy_rows(store, start_text, end_text))

    depots: list[dict[str, Any]] = []
    depot_codes = sorted({str(asset["depot_code"]) for asset in all_assets})
    for code in depot_codes:
        depot_assets = [asset for asset in assets if asset["depot_code"] == code]
        depot_excluded = sum(
            1
            for asset in all_assets
            if asset["depot_code"] == code and asset["status"] in _EXCLUDED_STATUSES
        )
        depots.append(
            {
                "depot_code": code,
                "excluded_assets": depot_excluded,
                **_summary(depot_assets, merged, window_seconds),
            }
        )

    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "excluded_assets": excluded,
        **_summary(assets, merged, window_seconds),
        "depots": depots,
        "days": _occupancy_days(assets, merged, start, end),
    }
