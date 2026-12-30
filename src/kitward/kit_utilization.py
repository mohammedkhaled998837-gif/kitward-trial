"""Kit utilization over a window: whole-kit versus partial use.

A kit earns its keep when it goes out whole. This module answers,
read-only, how much of a window each kit spent with every component
booked at once, how much with only some components booked, and how
much completely idle, alongside the per-component booked time behind
those figures. Every number is exact seconds; percentages are exact
fractions rounded half-up to two decimals only for reporting.

The window is half-open. Booked time is the merged overlap of
``confirmed`` and ``fulfilled`` reservation lines with the window,
clipped at both ends, so a hire straddling a boundary contributes
only its inside part and a hire merely touching an endpoint counts
for nothing. Drafts, cancellations and expiries never held an asset
and contribute nothing. Overlapping lines on one asset, which the
booking rules should prevent, are merged before counting, so no
component can exceed 100 percent; ``reservation_lines`` still counts
the lines as recorded.

Three kit-level measures are kept apart because they answer
different questions. ``whole_kit_seconds`` is the intersection of
every component's booked stretches: time all components were booked
simultaneously, not necessarily on the same reservation.
``any_component_seconds`` is their union, and
``partial_seconds`` is the difference, time the kit was broken up.
``idle_seconds`` is the rest of the window. Whole plus partial plus
idle always equals the window. Separately,
``whole_kit_reservations`` counts overlapping reservations whose
lines include every component (extra assets on the reservation do
not disqualify it) and ``partial_reservations`` those including
some but not all, so a manager can tell a kit hired whole from one
whose parts merely coincided.

Kit membership is the current register: the tables keep no
membership history, so a component added yesterday is measured
against the whole window and one removed yesterday is absent from
it. Retired and lost components stay listed with their status and
their historical bookings still count, because the time was real;
``has_unrentable_component`` flags that the kit cannot go out whole
today regardless of its history. An asset in several kits counts in
each of them, so totals are kit-seconds, not fleet seconds, and a
reservation can be whole for one kit and partial for another. An
empty kit, only possible through direct table writes, reports zero
seconds and ``None`` percentages rather than a fabricated rate, and
ranks last. Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.kit_utilization_entry import kit_entry as _kit_entry
from kitward.kit_utilization_support import Instant
from kitward.kit_utilization_support import checked_limit as _checked_limit
from kitward.kit_utilization_support import merge as _merge
from kitward.kit_utilization_support import present as _present
from kitward.kit_utilization_support import window as _window
from kitward.scoped_trend_support import kit_register as _kit_register
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import exact_percent as _percent
from kitward.validation import require_code

__all__ = [
    "Instant",
    "kit_utilization",
    "kit_utilization_report",
    "kit_utilization_rows",
]


def kit_utilization_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked kit utilization over the half-open window. Read-only.

    Kits rank by exact component utilization, then whole-kit share,
    then code; empty kits are unranked and last. ``limit`` (1 to
    1000) caps the ranked list after ranking while totals cover
    every selected kit. ``kit_code`` narrows to one registered kit.
    See the module docstring for the booked-time and whole-kit
    definitions.
    """
    start, end = _window(starts_at, ends_at)
    checked_limit = _checked_limit(limit)
    window_seconds = int((end - start).total_seconds())

    kits, kit_ids = _kit_register(store, kit_code)

    components_by_kit: dict[int, list[dict[str, Any]]] = {kit_id: [] for kit_id in kit_ids}
    component_ids: set[int] = set()
    for row in store.fetch_all(
        """
        SELECT ki.kit_id AS kit_id, a.id AS asset_id, a.code AS asset_code,
               a.name AS asset_name, a.status AS status,
               a.daily_rate_cents AS daily_rate_cents,
               c.code AS category_code, d.code AS depot_code
        FROM kit_items ki
        JOIN assets a ON a.id = ki.asset_id
        JOIN categories c ON c.id = a.category_id
        JOIN depots d ON d.id = a.depot_id
        ORDER BY ki.kit_id, a.code
        """
    ):
        if int(row["kit_id"]) in kit_ids:
            components_by_kit[int(row["kit_id"])].append(dict(row))
            component_ids.add(int(row["asset_id"]))

    # One set-based pass over the window; lines are clipped here and
    # merged per asset in Python, where the kit intersections live.
    raw: dict[int, list[tuple[datetime, datetime]]] = {}
    line_counts: dict[int, int] = {}
    reservations: dict[int, set[int]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id AS reservation_id, rl.asset_id AS asset_id,
               MAX(r.starts_at, ?) AS clipped_start,
               MIN(r.ends_at, ?) AS clipped_end
        FROM reservation_lines rl
        JOIN reservations r ON r.id = rl.reservation_id
        WHERE r.status IN ('confirmed', 'fulfilled')
          AND r.starts_at < ?
          AND r.ends_at > ?
        ORDER BY rl.asset_id, clipped_start, clipped_end
        """,
        (format_instant(start), format_instant(end), format_instant(end), format_instant(start)),
    ):
        asset_id = int(row["asset_id"])
        if asset_id not in component_ids:
            continue
        raw.setdefault(asset_id, []).append(
            (parse_instant(str(row["clipped_start"])), parse_instant(str(row["clipped_end"])))
        )
        line_counts[asset_id] = line_counts.get(asset_id, 0) + 1
        reservations.setdefault(int(row["reservation_id"]), set()).add(asset_id)
    booked = {asset_id: _merge(stretches) for asset_id, stretches in raw.items()}

    entries = [
        _kit_entry(
            dict(kit),
            components_by_kit[int(kit["id"])],
            booked,
            line_counts,
            reservations,
            window_seconds,
        )
        for kit in kits
    ]
    ranked = sorted(
        (entry for entry in entries if entry["_utilization"] is not None),
        key=lambda entry: (-entry["_utilization"], -entry["_whole"], entry["kit_code"]),
    )
    for rank, entry in enumerate(ranked, start=1):
        entry["rank"] = rank
    ordered = ranked + [entry for entry in entries if entry["_utilization"] is None]

    totals_booked = sum(int(entry["component_booked_seconds"]) for entry in entries)
    totals_capacity = sum(int(entry["component_capacity_seconds"]) for entry in entries)
    totals = {
        "kit_count": len(entries),
        "empty_kit_count": sum(1 for entry in entries if entry["empty"]),
        "component_slots": sum(int(entry["component_count"]) for entry in entries),
        "distinct_component_assets": len(component_ids),
        "component_booked_seconds": totals_booked,
        "component_capacity_seconds": totals_capacity,
        "utilization_percent": _present(_percent(totals_booked, totals_capacity)),
        "whole_kit_seconds": sum(int(entry["whole_kit_seconds"]) for entry in entries),
        "any_component_seconds": sum(int(entry["any_component_seconds"]) for entry in entries),
        "partial_seconds": sum(int(entry["partial_seconds"]) for entry in entries),
        "whole_kit_reservations": sum(int(entry["whole_kit_reservations"]) for entry in entries),
        "partial_reservations": sum(int(entry["partial_reservations"]) for entry in entries),
        "idle_kit_count": sum(
            1 for entry in entries if not entry["empty"] and entry["any_component_seconds"] == 0
        ),
        "fully_booked_kit_count": sum(
            1
            for entry in entries
            if not entry["empty"] and entry["whole_kit_seconds"] == window_seconds
        ),
    }
    for entry in ordered:
        del entry["_utilization"]
        del entry["_whole"]
    shown = ordered[:checked_limit] if checked_limit is not None else ordered
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "window_seconds": window_seconds,
        "kits": shown,
        "totals": totals,
    }


def kit_utilization(
    store: Store, kit_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One kit's utilization entry, keeping its fleet rank.

    An unknown code is ``kit_not_found``, never a zero-filled entry:
    a mistyped code must not read as a quiet kit.
    """
    wanted = require_code(kit_code, field="kit_code")
    report = kit_utilization_report(store, starts_at, ends_at)
    for entry in report["kits"]:
        if entry["kit_code"] == wanted:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "window_seconds": report["window_seconds"],
                **entry,
            }
    raise NotFoundError(f"no kit with code {wanted!r}", code="kit_not_found")


def kit_utilization_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per kit for CSV or table.

    A mapping that did not come from :func:`kit_utilization_report`
    is refused rather than guessed at.
    """
    kits = report.get("kits") if isinstance(report, Mapping) else None
    if not isinstance(kits, list):
        raise ValidationError("report must come from kit_utilization_report", code="bad_report")
    keys = (
        "kit_code",
        "kit_name",
        "rank",
        "component_count",
        "empty",
        "has_unrentable_component",
        "component_booked_seconds",
        "component_capacity_seconds",
        "utilization_percent",
        "whole_kit_seconds",
        "whole_kit_percent",
        "any_component_seconds",
        "any_component_percent",
        "partial_seconds",
        "partial_percent",
        "idle_seconds",
        "idle_percent",
        "peak_concurrent_components",
        "whole_kit_reservations",
        "partial_reservations",
    )
    rows: list[dict[str, Any]] = []
    for kit in kits:
        if not isinstance(kit, Mapping) or any(key not in kit for key in keys):
            raise ValidationError("report must come from kit_utilization_report", code="bad_report")
        rows.append({key: kit[key] for key in keys})
    return rows
