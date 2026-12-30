"""Asset lifecycle timeline: every recorded event for one asset.

The asset's story is scattered by design: rentals, maintenance,
inspections and transfers live in tables, while documents, insurance,
rate changes, warranty claims, fuel purchases and disposal live as
audit-log markers, and registration, status moves and meter updates
exist only as audit rows. This module merges all of them into one
chronological, structured timeline so an operator (or a buyer doing
due diligence) can read an asset's whole life in one place instead of
joining six registers by hand.

Each event carries the instant it belongs at, a ``kind``, where it
came from (``source``: ``table``, ``marker`` or ``audit``), the source
row id, a short ``title`` and a ``detail`` mapping with the exact
figures. Business instants are used where the record has one (a
rental checks out when it checks out, a rate change applies from its
effective instant, fuel was bought when it was bought); register
entries with no business instant of their own (documents, insurance
policies) sit at the instant they were recorded, with their windows
in the detail. Nothing is invented: a marker whose detail cannot be
read is counted in ``unreadable_records`` and left out, never guessed
at, and table rows are reported with their current status, which is
the only status the tables keep.

Ordering is exact and deterministic: by instant, then by a fixed
kind rank (registration first, disposal last), then by source id, so
two events in the same second always come out in the same order.
The timeline is read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import markers
from kitward.asset_lifecycle_events import EVENT_KINDS
from kitward.asset_lifecycle_events import RANK as _RANK
from kitward.asset_lifecycle_events import audit_events as _audit_events
from kitward.asset_lifecycle_events import table_events as _table_events
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import _shown_value, require_int

__all__ = ["EVENT_KINDS", "MAX_LIMIT", "asset_timeline", "timeline_rows"]

MAX_LIMIT = 10_000

_ASSET_COLUMNS = (
    "a.id AS id, a.code AS code, a.name AS name, a.serial AS serial, "
    "a.status AS status, a.created_at AS created_at, "
    "a.daily_rate_cents AS daily_rate_cents, a.deposit_cents AS deposit_cents, "
    "a.replacement_cents AS replacement_cents, a.meter_hours AS meter_hours, "
    "d.code AS depot_code"
)


def _checked_kinds(kinds: Any) -> tuple[str, ...] | None:
    if kinds is None:
        return None
    if isinstance(kinds, str) or not isinstance(kinds, (list, tuple)):
        raise ValidationError("kinds must be a list of event kinds", code="bad_kinds")
    if not kinds:
        raise ValidationError("kinds must name at least one event kind", code="bad_kinds")
    wanted: list[str] = []
    for kind in kinds:
        if kind not in EVENT_KINDS:
            raise ValidationError(
                f"kind must be one of {', '.join(EVENT_KINDS)}, got {_shown_value(kind)}",
                code="bad_choice",
            )
        if kind not in wanted:
            wanted.append(str(kind))
    return tuple(wanted)


def _bound(value: datetime | str | None, *, field: str) -> datetime | None:
    if value is None:
        return None
    return markers.stored_moment(value, field=field)


def asset_timeline(
    store: Store,
    asset_code: str,
    *,
    starts_at: datetime | str | None = None,
    ends_at: datetime | str | None = None,
    kinds: Any = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The asset's whole recorded life, oldest first.

    ``starts_at``/``ends_at`` bound the event instant half-openly
    (either may be given alone); ``kinds`` narrows to named event
    kinds; ``limit`` caps how many events are returned after sorting,
    with ``truncated`` saying whether any were left out and
    ``total_events`` counting everything that matched. Counts by kind
    describe the matched events before the limit, so a capped page
    never understates the life. An unknown asset is an error, not an
    empty timeline.
    """
    wanted = _checked_kinds(kinds)
    start = _bound(starts_at, field="starts_at")
    end = _bound(ends_at, field="ends_at")
    if start is not None and end is not None and end <= start:
        raise ValidationError("timeline window must end after it starts", code="bad_window")
    cap = None if limit is None else require_int(limit, field="limit", minimum=1, maximum=MAX_LIMIT)
    asset = markers.asset_row(store, asset_code, columns=_ASSET_COLUMNS)
    events = _table_events(store, asset)
    audit_events, unreadable = _audit_events(store, int(asset["id"]))
    events.extend(audit_events)
    if wanted is not None:
        events = [event for event in events if event["kind"] in wanted]
    if start is not None:
        events = [e for e in events if parse_instant(str(e["at"])) >= start]
    if end is not None:
        events = [e for e in events if parse_instant(str(e["at"])) < end]
    events.sort(key=lambda e: (str(e["at"]), _RANK[str(e["kind"])], int(e["source_id"])))
    counts = {kind: 0 for kind in EVENT_KINDS if wanted is None or kind in wanted}
    for event in events:
        counts[str(event["kind"])] += 1
    total = len(events)
    shown = events if cap is None else events[:cap]
    return {
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "depot_code": asset["depot_code"],
        "status": asset["status"],
        "registered_at": asset["created_at"],
        "window": {
            "starts_at": format_instant(start) if start is not None else None,
            "ends_at": format_instant(end) if end is not None else None,
        },
        "events": shown,
        "event_count": len(shown),
        "total_events": total,
        "truncated": len(shown) < total,
        "counts_by_kind": counts,
        "first_event_at": shown[0]["at"] if shown else None,
        "last_event_at": shown[-1]["at"] if shown else None,
        "unreadable_records": unreadable,
    }


def timeline_rows(timeline: dict[str, Any]) -> list[dict[str, Any]]:
    """Flat rows for CSV/table rendering, one per shown event."""
    if not isinstance(timeline, dict) or not isinstance(timeline.get("events"), list):
        raise ValidationError("timeline must come from asset_timeline", code="bad_timeline")
    return [
        {
            "asset_code": timeline.get("asset_code"),
            "at": event["at"],
            "kind": event["kind"],
            "source": event["source"],
            "source_id": event["source_id"],
            "title": event["title"],
        }
        for event in timeline["events"]
    ]
