"""Disposal marker records: the audit-log state behind asset disposal.

State is a marker convention over the audit log, not a table: latest
disposal row wins, each detail JSON carrying exact figures. An
unparseable marker means state ``unknown`` and refuses transitions
rather than guessing. :mod:`kitward.asset_disposal` owns the workflow
transitions; this module owns reading and shaping the records.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.errors import StateError
from kitward.markers import parse_detail
from kitward.store import Store
from kitward.timeparse import format_instant

# Disposal steps are audit rows under these actions; see module docstring.
PROPOSED_ACTION = "asset_disposal.proposed"
APPROVED_ACTION = "asset_disposal.approved"
REJECTED_ACTION = "asset_disposal.rejected"
COMPLETED_ACTION = "asset_disposal.completed"
_ACTIONS = (PROPOSED_ACTION, APPROVED_ACTION, REJECTED_ACTION, COMPLETED_ACTION)

_STATE_BY_ACTION = {
    PROPOSED_ACTION: "proposed",
    APPROVED_ACTION: "approved",
    REJECTED_ACTION: "rejected",
    COMPLETED_ACTION: "completed",
}


def _parse_record(row: dict[str, Any]) -> dict[str, Any]:
    """One audit row as a record; non-JSON detail stays raw, ``parsed`` false."""
    detail = parse_detail(row)
    parsed = detail is not None
    return {
        "id": int(row["id"]),
        "actor": row["actor"],
        "action": row["action"],
        "state": _STATE_BY_ACTION[str(row["action"])] if parsed else "unknown",
        "detail": detail if parsed else row["detail"],
        "parsed": parsed,
        "recorded_at": row["created_at"],
    }


def _records(store: Store, asset_id: int) -> list[dict[str, Any]]:
    """Every disposal marker for one asset, oldest first."""
    rows = store.fetch_all(
        "SELECT id, actor, action, detail, created_at FROM audit_log "
        "WHERE entity = 'asset' AND entity_id = ? AND action IN (?, ?, ?, ?) "
        "ORDER BY id",
        (asset_id, *_ACTIONS),
    )
    return [_parse_record(row) for row in rows]


def _open_proposal(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The proposal an open (proposed/approved) disposal was made under."""
    proposal: dict[str, Any] | None = next(
        (
            record
            for record in reversed(records)
            if record["action"] == PROPOSED_ACTION and record["parsed"]
        ),
        None,
    )
    return proposal


def _refuse_unknown(asset: dict[str, Any], current: dict[str, Any] | None) -> None:
    if current is not None and not current["parsed"]:
        raise StateError(
            f"asset {asset['code']!r} has an unreadable disposal record "
            f"(audit row {current['id']}); refusing to guess its state",
            code="disposal_record_corrupt",
        )


def _written(actor: str, action: str, detail: dict[str, Any], moment: datetime) -> dict[str, Any]:
    """The record just audited, without re-reading it back."""
    return {
        "actor": actor,
        "action": action,
        "state": _STATE_BY_ACTION[action],
        "detail": detail,
        "parsed": True,
        "recorded_at": format_instant(moment),
    }


def _summary(asset: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    """One disposal record flattened with its asset, for return values."""
    detail = record["detail"] if record["parsed"] else {}
    return {
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "depot_code": asset["depot_code"],
        "asset_status": asset["status"],
        "state": record["state"],
        "actor": record["actor"],
        "recorded_at": record["recorded_at"],
        **detail,
    }
