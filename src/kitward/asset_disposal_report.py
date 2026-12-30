"""Read side of the disposal workflow: current status and reporting.

:mod:`kitward.asset_disposal` owns the recorded transitions; this
module only reads the disposal markers back, per asset for
:func:`disposal_status` and fleet-wide for :func:`disposal_report`.
Unparseable markers are counted, never totalled or guessed at.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.disposal_records import _ACTIONS, _open_proposal, _parse_record, _records, _summary
from kitward.errors import ValidationError
from kitward.markers import asset_row as _markers_asset_row
from kitward.markers import evaluation_moment
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

_ASSET_COLUMNS = (
    "a.id, a.code, a.name, a.status, a.replacement_cents, a.created_at, d.code AS depot_code"
)


def moment(value: datetime | None, *, field: str = "as_of") -> datetime:
    return evaluation_moment(value, field=field)


def asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return _markers_asset_row(store, asset_code, columns=_ASSET_COLUMNS)


def disposal_status(store: Store, asset_code: str) -> dict[str, Any]:
    """Current disposal state (``none`` or latest step) with full history."""
    asset = asset_row(store, asset_code)
    records = _records(store, int(asset["id"]))
    history = [
        {key: record[key] for key in ("id", "actor", "action", "state", "detail", "recorded_at")}
        for record in records
    ]
    if not records:
        base = {
            "asset_code": asset["code"],
            "asset_name": asset["name"],
            "depot_code": asset["depot_code"],
            "asset_status": asset["status"],
            "state": "none",
        }
        return {**base, "history": []}
    return {**_summary(asset, records[-1]), "history": history}


def disposal_report(
    store: Store,
    starts_at: datetime | None = None,
    ends_at: datetime | None = None,
) -> dict[str, Any]:
    """Completed disposals in a half-open ``completed_at`` window (either
    bound optional), exact totals by kind, plus all pending disposals;
    unparseable markers are counted, never totalled."""
    start = moment(starts_at, field="starts_at") if starts_at is not None else None
    end = moment(ends_at, field="ends_at") if ends_at is not None else None
    if start is not None and end is not None and end <= start:
        raise ValidationError(
            f"ends_at {format_instant(end)} must be after starts_at {format_instant(start)}",
            code="bad_window",
        )
    # One set-based read of every disposal marker, grouped by asset in
    # memory; a per-asset query here would grow with the fleet.
    rows = store.fetch_all(
        "SELECT a.id AS asset_id, a.code, a.name, a.status, d.code AS depot_code, "
        "l.id, l.actor, l.action, l.detail, l.created_at "
        "FROM audit_log l JOIN assets a ON a.id = l.entity_id "
        "JOIN depots d ON d.id = a.depot_id "
        "WHERE l.entity = 'asset' AND l.action IN (?, ?, ?, ?) "
        "ORDER BY a.code, l.id",
        _ACTIONS,
    )
    by_asset: dict[int, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    for row in rows:
        asset = {key: row[key] for key in ("code", "name", "status", "depot_code")}
        asset["id"] = row["asset_id"]
        by_asset.setdefault(int(row["asset_id"]), (asset, []))[1].append(_parse_record(row))
    completed: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []
    unreadable = 0
    for asset, records in by_asset.values():
        current = records[-1]
        if not current["parsed"]:
            unreadable += 1
            continue
        if current["state"] in ("proposed", "approved"):
            proposal = _open_proposal(records)
            assert proposal is not None
            pending.append({**_summary(asset, proposal), "state": current["state"]})
        elif current["state"] == "completed":
            completed_at = parse_instant(
                str(current["detail"].get("completed_at", current["recorded_at"])),
                field="completed_at",
            )
            if start is not None and completed_at < start:
                continue
            if end is not None and completed_at >= end:
                continue
            completed.append(_summary(asset, current))
    completed.sort(key=lambda row: (str(row.get("completed_at", "")), str(row["asset_code"])))

    def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "count": len(rows),
            "proceeds_cents": sum(int(row.get("proceeds_cents") or 0) for row in rows),
            "book_value_cents": sum(int(row.get("book_value_cents") or 0) for row in rows),
            "gain_loss_cents": sum(int(row.get("gain_loss_cents") or 0) for row in rows),
        }

    return {
        "starts_at": format_instant(start) if start is not None else None,
        "ends_at": format_instant(end) if end is not None else None,
        "completed": completed,
        "pending": pending,
        "by_kind": {
            kind: totals([row for row in completed if row.get("kind") == kind])
            for kind in ("sold", "write_off")
        },
        "totals": totals(completed),
        "unreadable_records": unreadable,
    }
