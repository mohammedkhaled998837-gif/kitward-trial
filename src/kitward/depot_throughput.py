"""Depot throughput: counter work, flow balance and backlog per depot.

Where depot efficiency divides money by capacity, this report counts the work
itself over a half-open window: rentals checked out and returned (distinct
rentals and the asset lines inside them), delivery and collection jobs
completed, maintenance orders done, inspections recorded, and received
transfers in and out. Their sum is ``counter_movements``.

Attribution is by the asset's current home depot. A cross-depot rental or job
counts once in each depot it touched, so depot rows and attributed totals can
sum above the distinct fleet counts, which sit beside the totals. Received
transfers count in their start window, as in depot efficiency. Rates divide
by the exact window length and current asset counts; the index is movements
per asset against the fleet's attributed movements per asset (100 is the
fleet), ``unrated`` with index ``None`` when a depot has no assets or the
fleet no movements. Ranking is by movements, then movements per rentable
asset, then code, unrated depots last. A return after ``due_at`` is late, as
in the scorecard. Backlog is rentals still out at the window end (and the
overdue subset) plus open maintenance due before it, by current status: work
finished after the end reads finished, so it is a position, not a rebuild.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.depot_throughput_counts import BACKLOG_KEYS as _BACKLOG_KEYS
from kitward.depot_throughput_counts import COUNT_KEYS as _COUNT_KEYS
from kitward.depot_throughput_counts import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.depot_throughput_counts import MOVEMENT_KEYS as _MOVEMENT_KEYS
from kitward.depot_throughput_counts import SECONDS_PER_DAY, Instant
from kitward.depot_throughput_counts import backlog as _backlog
from kitward.depot_throughput_counts import depots as _depots
from kitward.depot_throughput_counts import distinct_counts as _distinct_counts
from kitward.depot_throughput_counts import durations as _durations
from kitward.depot_throughput_counts import event_counts as _event_counts
from kitward.depot_throughput_counts import moment as _moment
from kitward.depot_throughput_counts import rental_counts as _rental_counts
from kitward.depot_throughput_row import row as _row
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import rounded as _two_decimals
from kitward.validation import require_code

__all__ = [
    "SECONDS_PER_DAY",
    "Instant",
    "depot_throughput",
    "throughput_report",
    "throughput_rows",
]


def throughput_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked depot throughput for the half-open window. Read-only.

    ``depot_code`` narrows the list to one depot and ``limit`` caps
    it after ranking; totals always cover every depot. Fractional
    seconds are refused, never truncated.
    """
    if limit is not None and (
        isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000
    ):
        # Never render the value: absurd digit counts crash formatting.
        raise ValidationError("limit must be a whole number from 1 to 1000", code="bad_int")
    start, end = _ordered_window(starts_at, ends_at, _moment)
    window_seconds = int((end - start).total_seconds())
    if window_seconds > _MAX_WINDOW_DAYS * SECONDS_PER_DAY:
        raise ValidationError(f"window must be at most {_MAX_WINDOW_DAYS} days", code="bad_window")
    start_text, end_text = format_instant(start), format_instant(end)
    depots = _depots(store)
    selected: str | None = None
    if depot_code is not None:
        selected = require_code(depot_code, field="depot_code")
        if selected not in {row["depot_code"] for row in depots}:
            raise NotFoundError(f"no depot with code {selected!r}", code="depot_not_found")
    rentals = _rental_counts(store, start_text, end_text)
    events = _event_counts(store, start_text, end_text)
    durations, distinct_durations = _durations(store, start_text, end_text)
    backlog = _backlog(store, end_text)
    counts: dict[str, dict[str, int]] = {}
    for depot in depots:
        code = str(depot["depot_code"])
        merged = dict.fromkeys(_COUNT_KEYS, 0)
        merged.update(rentals.get(code, {}))
        merged.update(events.get(code, {}))
        counts[code] = merged
    fleet_counts = {k: sum(c[k] for c in counts.values()) for k in _COUNT_KEYS}
    fleet_movements = sum(fleet_counts[k] for k in _MOVEMENT_KEYS)
    fleet_assets = sum(int(d["asset_count"]) for d in depots)
    fleet_late = (
        Fraction(fleet_counts["late_returns"] * 100, fleet_counts["returns"])
        if fleet_counts["returns"] > 0
        else None
    )
    blank_backlog = dict.fromkeys(_BACKLOG_KEYS, 0)
    rows = [
        _row(
            depot,
            counts=counts[str(depot["depot_code"])],
            durations=durations.get(str(depot["depot_code"]), []),
            backlog=backlog.get(str(depot["depot_code"]), blank_backlog),
            window_seconds=window_seconds,
            fleet_movements=fleet_movements,
            fleet_assets=fleet_assets,
            fleet_late_rate=fleet_late,
        )
        for depot in depots
    ]
    rated = sorted(
        (r for r in rows if r["asset_count"] > 0),
        key=lambda r: (
            -int(r["counter_movements"]),
            -(
                Fraction(int(r["counter_movements"]), int(r["rentable_asset_count"]))
                if r["rentable_asset_count"] > 0
                else Fraction(-1)
            ),
            str(r["depot_code"]),
        ),
    )
    for position, row in enumerate(rated, start=1):
        row["rank"] = position
    unrated = sorted((r for r in rows if r["asset_count"] == 0), key=lambda r: str(r["depot_code"]))
    ranked = rated + unrated
    if selected is not None:
        ranked = [r for r in ranked if r["depot_code"] == selected]
    if limit is not None:
        ranked = ranked[:limit]
    # Totals reuse the row builder on attributed sums; duration
    # figures use distinct rentals, counted once per hire.
    fleet_backlog = {k: sum(int(r[k]) for r in rows) for k in _BACKLOG_KEYS}
    totals = _row(
        {
            "depot_code": "totals",
            "name": "Totals",
            "active": True,
            "asset_count": fleet_assets,
            "rentable_asset_count": sum(int(d["rentable_asset_count"]) for d in depots),
            "unrentable_asset_count": sum(int(d["unrentable_asset_count"]) for d in depots),
        },
        counts=fleet_counts,
        durations=distinct_durations,
        backlog=fleet_backlog,
        window_seconds=window_seconds,
        fleet_movements=fleet_movements,
        fleet_assets=fleet_assets,
        fleet_late_rate=fleet_late,
    )
    for key in ["depot_code", "name", "active", "rank", "band", "throughput_index"]:
        totals.pop(key)
    totals.pop("movement_share_percent")
    totals.pop("reasons")
    totals.update(_distinct_counts(store, start_text, end_text))
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "window_seconds": window_seconds,
        "window_days": _two_decimals(Fraction(window_seconds, SECONDS_PER_DAY)),
        "depots": ranked,
        "depot_count": len(depots),
        "rated_count": len(rated),
        "unrated_count": len(unrated),
        "totals": totals,
    }


def depot_throughput(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's throughput row, keeping its fleet rank and index."""
    code = require_code(depot_code, field="depot_code")
    report = throughput_report(store, starts_at, ends_at, depot_code=code)
    keys = ("starts_at", "ends_at", "window_seconds", "window_days", "totals")
    return {**{key: report[key] for key in keys}, "depot": report["depots"][0]}


def throughput_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten to one scalar row per depot; reasons join into one cell."""
    depots = report.get("depots")
    if not isinstance(depots, list) or not all(
        isinstance(row, Mapping) and "depot_code" in row and "reasons" in row for row in depots
    ):
        raise ValidationError("throughput_rows needs a throughput_report result", code="bad_report")
    rows: list[dict[str, Any]] = []
    for row in depots:
        flat = dict(row)
        flat["reasons"] = ";".join(str(reason) for reason in flat.pop("reasons"))
        rows.append(flat)
    return rows
