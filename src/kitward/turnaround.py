"""Turnaround queue: returned equipment is not rentable until ready.

A return puts every returned asset that is still ``available`` into
turnaround (cleaning and inspection). While an asset has an open queue
row it cannot be checked out, and a booking starting now or in the
past cannot be confirmed; a future booking can, with a note naming the
queue entry, because cleaning can meet a future promise. A named
operator marks it ready, which
closes the row and writes the audit entry. The register status itself
is untouched, so fleet reports keep their four statuses and the queue
is the one place that says "back, but not ready for rent yet".

Queue rows are history, not just state: ready rows stay, so how long
turnaround took and who cleared it remain answerable. A corrupt queue
row is a read error, never an empty queue.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import EnvironmentError_, NotFoundError, StateError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import optional_text, require_actor, require_code

__all__ = [
    "list_turnaround",
    "mark_ready",
    "open_queue_row",
    "queue_asset",
    "queue_returned_assets",
]

_SELECT = (
    "SELECT q.id, q.asset_id, a.code AS asset_code, a.name AS asset_name, "
    "a.status AS asset_status, d.code AS depot_code, q.rental_id, "
    "q.queued_at, q.ready_at, q.ready_by, q.note "
    "FROM turnaround_queue q "
    "JOIN assets a ON a.id = q.asset_id "
    "JOIN depots d ON d.id = a.depot_id"
)


def _read_failed(exc: Exception) -> EnvironmentError_:
    return EnvironmentError_(
        f"turnaround queue could not be read: {exc}; this is a read error, not an empty queue",
        code="turnaround_read_failed",
    )


def _checked_row(row: dict[str, Any]) -> dict[str, Any]:
    """Validate stored instants; a corrupt row is a read error."""
    try:
        parse_instant(str(row["queued_at"]), field="queued_at")
        if row["ready_at"] is not None:
            parse_instant(str(row["ready_at"]), field="ready_at")
    except ValidationError as exc:
        raise _read_failed(exc) from exc
    return row


def _aware(moment: datetime | None, *, field: str) -> datetime:
    if moment is None:
        return utc_now()
    if not isinstance(moment, datetime) or moment.tzinfo is None or moment.utcoffset() is None:
        raise ValidationError(
            f"{field} must be an aware datetime with an explicit offset", code="bad_time"
        )
    return moment


def _asset(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="asset code")
    row = store.fetch_one("SELECT * FROM assets WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no asset with code {cleaned!r}", code="asset_not_found")
    return row


def open_queue_row(store: Store, asset_id: int) -> dict[str, Any] | None:
    """The open (not ready) queue row for an asset, or None."""
    try:
        row = store.fetch_one(_SELECT + " WHERE q.asset_id = ? AND q.ready_at IS NULL", (asset_id,))
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc
    return _checked_row(row) if row is not None else None


def _insert(
    store: Store,
    actor: str,
    asset: dict[str, Any],
    *,
    rental_id: int | None,
    at: datetime,
    note: str,
) -> dict[str, Any]:
    cursor = store.connection.execute(
        "INSERT INTO turnaround_queue(asset_id, rental_id, queued_at, note) VALUES (?, ?, ?, ?)",
        (asset["id"], rental_id, format_instant(at), note),
    )
    store.audit(
        actor,
        "turnaround.queue",
        "asset",
        int(asset["id"]),
        f"{asset['code']} queued for turnaround"
        + (f" after rental {rental_id}" if rental_id is not None else ""),
    )
    row = store.fetch_one(_SELECT + " WHERE q.id = ?", (cursor.lastrowid,))
    assert row is not None
    return _checked_row(row)


def queue_asset(
    store: Store,
    actor: str,
    asset_code: str,
    *,
    at: datetime | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Put one asset into turnaround by hand (dirty yard return, failed check)."""
    actor = require_actor(actor)
    moment = _aware(at, field="at")
    cleaned_note = optional_text(note, field="note")
    with store.transaction():
        asset = _asset(store, asset_code)
        if asset["status"] != "available":
            raise StateError(
                f"asset {asset['code']!r} is {asset['status']}; only an available "
                "asset enters turnaround",
                code="asset_unavailable",
            )
        if open_queue_row(store, int(asset["id"])) is not None:
            raise StateError(
                f"asset {asset['code']!r} is already in turnaround and not ready",
                code="already_in_turnaround",
            )
        return _insert(store, actor, asset, rental_id=None, at=moment, note=cleaned_note)


def queue_returned_assets(
    store: Store,
    actor: str,
    rental_id: int,
    asset_ids: list[int],
    *,
    at: datetime,
) -> list[str]:
    """Queue a return's assets inside the return transaction.

    Assets no longer ``available`` (retired, lost or sent to maintenance
    while out) and assets already queued are skipped: the queue only
    holds equipment that would otherwise go straight back out.
    Returns the queued asset codes, in code order.
    """
    queued: list[str] = []
    for asset_id in asset_ids:
        asset = store.fetch_one("SELECT * FROM assets WHERE id = ?", (asset_id,))
        if asset is None or asset["status"] != "available":
            continue
        if open_queue_row(store, asset_id) is not None:
            continue
        _insert(store, actor, asset, rental_id=rental_id, at=at, note="")
        queued.append(str(asset["code"]))
    return sorted(queued)


def list_turnaround(
    store: Store,
    *,
    depot_code: str | None = None,
    timezone_name: str = "UTC",
) -> list[dict[str, Any]]:
    """Open queue, oldest first, with queued time in the user's timezone."""
    try:
        zone = ZoneInfo(timezone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError(
            f"timezone {timezone_name!r} is not a known IANA timezone", code="bad_timezone"
        ) from exc
    clauses = ["q.ready_at IS NULL"]
    params: list[Any] = []
    if depot_code is not None:
        cleaned = require_code(depot_code, field="depot code")
        depot = store.fetch_one("SELECT id FROM depots WHERE code = ?", (cleaned,))
        if depot is None:
            raise NotFoundError(f"no depot with code {cleaned!r}", code="depot_not_found")
        clauses.append("a.depot_id = ?")
        params.append(depot["id"])
    try:
        rows = store.fetch_all(
            _SELECT + " WHERE " + " AND ".join(clauses) + " ORDER BY q.queued_at, q.id",
            tuple(params),
        )
    except sqlite3.Error as exc:
        raise _read_failed(exc) from exc
    result = []
    for row in rows:
        checked = _checked_row(row)
        queued = parse_instant(str(checked["queued_at"]), field="queued_at")
        checked["queued_at_local"] = queued.astimezone(zone).strftime("%Y-%m-%d %H:%M %Z")
        checked["timezone"] = timezone_name
        result.append(checked)
    return result


def mark_ready(
    store: Store,
    actor: str,
    asset_code: str,
    *,
    at: datetime | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Mark a queued asset ready for rent again, with an audit row."""
    actor = require_actor(actor)
    moment = _aware(at, field="at")
    cleaned_note = optional_text(note, field="note")
    with store.transaction():
        asset = _asset(store, asset_code)
        row = open_queue_row(store, int(asset["id"]))
        if row is None:
            raise StateError(
                f"asset {asset['code']!r} is not in turnaround; nothing to mark ready",
                code="not_in_turnaround",
            )
        queued_at = parse_instant(str(row["queued_at"]), field="queued_at")
        if moment < queued_at:
            raise ValidationError(
                f"ready time {format_instant(moment)} is before the asset entered "
                f"turnaround at {row['queued_at']}",
                code="ready_before_queued",
            )
        store.connection.execute(
            "UPDATE turnaround_queue SET ready_at = ?, ready_by = ?, "
            "note = CASE WHEN ? = '' THEN note ELSE ? END WHERE id = ?",
            (format_instant(moment), actor, cleaned_note, cleaned_note, row["id"]),
        )
        store.audit(
            actor,
            "turnaround.ready",
            "asset",
            int(asset["id"]),
            f"{asset['code']} ready for rent after turnaround since {row['queued_at']}",
        )
        updated = store.fetch_one(_SELECT + " WHERE q.id = ?", (row["id"],))
        assert updated is not None
        return _checked_row(updated)
