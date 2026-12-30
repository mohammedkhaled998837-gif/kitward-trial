"""Downtime analysis by cause: why assets were unavailable, exactly.

One read-only report over a half-open window ``[starts_at, ends_at)`` splitting
unavailable time by cause, in exact seconds and percents. Two causes are
recorded with windows, so two are measured. **Maintenance** is ``done`` and
``in_progress`` orders, broken down by order ``kind`` matched
case-insensitively; ``scheduled`` orders are only counted in
``scheduled_maintenance_orders``, never added as seconds. **Transfer** is
``received`` and ``in_transit`` transfers, whose recorded window stands for
transit; ``planned`` ones are only counted in ``planned_transfers``. Cancelled
records count nowhere. Time on hire is earning and idle time is available, so
neither is downtime; a failed inspection records an instant, not a window,
and is left to the condition report.

Attribution stays exact when records overlap, which booking rules should
prevent but direct writes can create. Each cause reports ``gross_seconds``
(its own windows merged and clipped), then the timeline is swept segment by
segment and every second attributed to one cause -- maintenance before
transfer, then earliest start -- so attributed seconds across causes and
kinds sum to ``downtime_seconds``. Gross minus attributed is
``overlap_seconds``. An asset registered mid-window is measured only from
registration; fleet seconds sum those effective windows. Assets registered at
or after ``ends_at`` are counted in ``excluded_not_in_service``; retired/lost
assets are excluded from the fleet report and counted in ``excluded_assets``
(:func:`asset_downtime` still answers for one, status shown). Percents are
exact rationals rounded half-up to two decimals; shares over zero are
``None``, never fabricated.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_downtime_attribution import CAUSES
from kitward.asset_downtime_attribution import attribute as _attribute
from kitward.asset_downtime_attribution import cause_rows as _cause_rows
from kitward.asset_downtime_attribution import kind_rows as _kind_rows
from kitward.asset_downtime_attribution import percent as _percent
from kitward.asset_report_support import checked_report_assets as _checked_assets
from kitward.asset_report_support import report_asset_entry as _report_asset_entry
from kitward.downtime_data import _assets, _events
from kitward.errors import ValidationError
from kitward.markers import stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.validation import require_code

Instant = datetime | str

_EXCLUDED_STATUSES = ("retired", "lost")

__all__ = [
    "CAUSES",
    "Instant",
    "asset_downtime",
    "downtime_report",
    "downtime_rows",
]


def _instant(value: Instant, *, field: str) -> datetime:
    """An aware instant; fractional seconds refused, never truncated.

    The shared guard refuses offset-less, broken or full-day tzinfo
    typed instead of reading wall time as local or crashing raw, and
    refuses overlong text before the parser can render it whole. A
    window bound is required, so ``None`` refuses rather than
    defaulting to now as the shared helper would.
    """
    if value is None:
        raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")
    return stored_moment(value, field=field)


def _asset_entry(
    row: dict[str, Any],
    raw_events: list[dict[str, Any]],
    planned: dict[str, int],
    window_start: datetime,
    window_end: datetime,
) -> dict[str, Any]:
    registered = parse_instant(str(row["created_at"]), field="created_at")
    effective_start = max(window_start, registered)
    window_seconds = int((window_end - effective_start).total_seconds())
    events = []
    for event in raw_events:
        starts = max(event["starts_at"], effective_start)
        ends = min(event["ends_at"], window_end)
        if ends > starts:
            events.append({**event, "starts_at": starts, "ends_at": ends})
    attributed, attributed_by_kind, downtime_seconds = _attribute(events)
    causes = _cause_rows(events, attributed, downtime_seconds, window_seconds)
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "registered_at": format_instant(registered),
        "partial_window": effective_start > window_start,
        "window_seconds": window_seconds,
        "downtime_seconds": downtime_seconds,
        "uptime_seconds": window_seconds - downtime_seconds,
        "downtime_percent": _percent(downtime_seconds, window_seconds),
        "availability_percent": _percent(window_seconds - downtime_seconds, window_seconds),
        "event_count": len(events),
        "overlap_seconds": sum(int(cause["gross_seconds"]) for cause in causes) - downtime_seconds,
        "causes": causes,
        "maintenance_kinds": _kind_rows(events, attributed_by_kind, downtime_seconds),
        "scheduled_maintenance_orders": planned.get("scheduled_maintenance_orders", 0),
        "planned_transfers": planned.get("planned_transfers", 0),
    }


def _sum(entries: list[dict[str, Any]], field: str) -> int:
    return sum(int(entry[field]) for entry in entries)


def _cause_totals(entries: list[dict[str, Any]], fleet_seconds: int) -> list[dict[str, Any]]:
    downtime_seconds = _sum(entries, "downtime_seconds")
    sums = {
        cause: {"event_count": 0, "gross_seconds": 0, "attributed_seconds": 0} for cause in CAUSES
    }
    for entry in entries:
        for row in entry["causes"]:
            for field in sums[str(row["cause"])]:
                sums[str(row["cause"])][field] += int(row[field])
    return [
        {
            "cause": cause,
            **sums[cause],
            "share_of_downtime_percent": _percent(
                sums[cause]["attributed_seconds"], downtime_seconds
            ),
            "percent_of_fleet_time": _percent(sums[cause]["attributed_seconds"], fleet_seconds),
        }
        for cause in CAUSES
    ]


def _report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    asset_code: str | None,
    depot_code: str | None,
    category_code: str | None,
    include_excluded_statuses: bool,
) -> dict[str, Any]:
    start = _instant(starts_at, field="starts_at")
    end = _instant(ends_at, field="ends_at")
    require_window(start, end)
    rows = _assets(store, asset_code, depot_code, category_code)
    events_by_asset, planned_by_asset = _events(store, format_instant(start), format_instant(end))
    entries: list[dict[str, Any]] = []
    excluded_assets = 0
    excluded_not_in_service = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") >= end:
            excluded_not_in_service += 1
            continue
        if not include_excluded_statuses and row["status"] in _EXCLUDED_STATUSES:
            excluded_assets += 1
            continue
        entries.append(
            _asset_entry(
                row,
                events_by_asset.get(int(row["id"]), []),
                planned_by_asset.get(int(row["id"]), {}),
                start,
                end,
            )
        )
    entries.sort(key=lambda entry: (-int(entry["downtime_seconds"]), str(entry["asset_code"])))
    fleet_seconds = _sum(entries, "window_seconds")
    downtime_seconds = _sum(entries, "downtime_seconds")
    kind_totals: dict[str, dict[str, Any]] = {}
    for entry in entries:
        for kind in entry["maintenance_kinds"]:
            key = str(kind["kind"]).strip().casefold()
            total = kind_totals.setdefault(
                key,
                {
                    "kind": kind["kind"],
                    "event_count": 0,
                    "gross_seconds": 0,
                    "attributed_seconds": 0,
                },
            )
            for field in ("event_count", "gross_seconds", "attributed_seconds"):
                total[field] += int(kind[field])
    maintenance_kinds = sorted(
        kind_totals.values(),
        key=lambda kind: (-int(kind["attributed_seconds"]), str(kind["kind"])),
    )
    for kind in maintenance_kinds:
        kind["share_of_downtime_percent"] = _percent(
            int(kind["attributed_seconds"]), downtime_seconds
        )
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "window_seconds": int((end - start).total_seconds()),
        "assets": entries,
        "totals": {
            "asset_count": len(entries),
            "excluded_assets": excluded_assets,
            "excluded_not_in_service": excluded_not_in_service,
            "fleet_seconds": fleet_seconds,
            "downtime_seconds": downtime_seconds,
            "uptime_seconds": fleet_seconds - downtime_seconds,
            "downtime_percent": _percent(downtime_seconds, fleet_seconds),
            "availability_percent": _percent(fleet_seconds - downtime_seconds, fleet_seconds),
            "assets_with_downtime": sum(
                1 for entry in entries if int(entry["downtime_seconds"]) > 0
            ),
            "event_count": _sum(entries, "event_count"),
            "overlap_seconds": _sum(entries, "overlap_seconds"),
            "scheduled_maintenance_orders": _sum(entries, "scheduled_maintenance_orders"),
            "planned_transfers": _sum(entries, "planned_transfers"),
            "causes": _cause_totals(entries, fleet_seconds),
            "maintenance_kinds": maintenance_kinds,
        },
    }


def downtime_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    asset_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """Fleet downtime by cause over the window, worst asset first."""
    return _report(
        store,
        starts_at,
        ends_at,
        asset_code=asset_code,
        depot_code=depot_code,
        category_code=category_code,
        include_excluded_statuses=False,
    )


def asset_downtime(
    store: Store, asset_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One asset's entry; retired/lost still answer, unborn refuse."""
    code = require_code(asset_code, field="asset_code")
    report = _report(
        store,
        starts_at,
        ends_at,
        asset_code=code,
        depot_code=None,
        category_code=None,
        include_excluded_statuses=True,
    )
    return _report_asset_entry(
        store,
        report,
        code,
        ("starts_at", "ends_at"),
        missing_message=f"asset {code!r} entered service at or after {report['ends_at']}",
        check_registered=False,
    )


def downtime_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    assets = _checked_assets(report, "a downtime report")
    fields = (
        "asset_code",
        "depot_code",
        "category_code",
        "status",
        "window_seconds",
        "downtime_seconds",
        "uptime_seconds",
        "downtime_percent",
        "availability_percent",
        "event_count",
        "overlap_seconds",
    )
    rows = []
    for entry in assets:
        attributed = {
            str(cause["cause"]): int(cause["attributed_seconds"]) for cause in entry["causes"]
        }
        rows.append(
            {
                **{field: entry[field] for field in fields},
                "maintenance_seconds": attributed.get("maintenance", 0),
                "transfer_seconds": attributed.get("transfer", 0),
            }
        )
    return rows
