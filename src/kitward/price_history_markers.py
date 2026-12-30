"""Reading rate-change markers back out of the audit log.

The writer side lives in :mod:`kitward.price_history`; this module is
the reading half of the same convention: which audit action carries a
rate change, how one marker row is parsed (malformed detail stays
unparsed rather than half-trusted), and whether a sequence of
changes forms a sound chain. Nothing here writes.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward.errors import StateError, ValidationError
from kitward.markers import stored_moment
from kitward.store import Store
from kitward.timeparse import format_instant

# Rate changes are audit rows under this action; see price_history.
RATE_CHANGE_ACTION = "asset.rate_change"

DETAIL_KEYS = frozenset(
    {"asset_code", "old_daily_rate_cents", "new_daily_rate_cents", "reason", "changed_at"}
)


def instant(value: datetime | str, *, field: str) -> datetime:
    """An aware instant at second precision, from a datetime or ISO text.

    Fractional seconds are refused rather than truncated: stored
    instants have second precision, and silently moving a change to a
    neighbouring second could put it on the wrong side of a booking.
    An offset-less tzinfo is naive in effect and a broken or full-day
    offset is no offset at all; both refuse typed via the shared
    marker helper, and the refused value is never rendered, so a huge
    garbage instant cannot produce a huge message.
    """
    if value is None:
        # stored_moment would default to now; a missing instant here is
        # a refusal (an unreadable marker), never "today".
        raise ValidationError(
            f"{field} must be an aware datetime or ISO-8601 text", code="bad_time"
        )
    if isinstance(value, str) and len(value.strip()) > 64:
        # No ISO-8601 instant is this long; refuse before the parser
        # can embed the whole refused text in its message.
        raise ValidationError(f"{field} is not an ISO-8601 instant", code="bad_time")
    return stored_moment(value, field=field)


def parse_marker(row: dict[str, Any], asset_code: str) -> dict[str, Any]:
    """One audit row as a change record; malformed detail stays unparsed.

    A marker counts as parsed only when every field the writer emits
    is present with the right shape, so a hand-edited row is reported
    as corrupt instead of being half-trusted.
    """
    record: dict[str, Any] = {
        "id": int(row["id"]),
        "actor": row["actor"],
        "recorded_at": row["created_at"],
        "parsed": False,
        "old_daily_rate_cents": None,
        "new_daily_rate_cents": None,
        "delta_cents": None,
        "reason": None,
        "changed_at": None,
    }
    try:
        detail = json.loads(str(row["detail"]))
    except json.JSONDecodeError:
        return record
    if not isinstance(detail, dict) or set(detail) != DETAIL_KEYS:
        return record
    old = detail["old_daily_rate_cents"]
    new = detail["new_daily_rate_cents"]
    if detail["asset_code"] != asset_code:
        return record
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in (old, new)):
        return record
    if not isinstance(detail["reason"], str) or not detail["reason"].strip():
        return record
    try:
        changed_at = instant(detail["changed_at"], field="changed_at")
    except ValidationError:
        return record
    record.update(
        parsed=True,
        old_daily_rate_cents=old,
        new_daily_rate_cents=new,
        delta_cents=new - old,
        reason=detail["reason"],
        changed_at=format_instant(changed_at),
    )
    return record


def changes(store: Store, asset: dict[str, Any]) -> list[dict[str, Any]]:
    """Every rate-change marker for one asset, in recording order."""
    rows = store.fetch_all(
        "SELECT id, actor, detail, created_at FROM audit_log "
        "WHERE entity = 'asset' AND entity_id = ? AND action = ? ORDER BY id",
        (asset["id"], RATE_CHANGE_ACTION),
    )
    return [parse_marker(row, str(asset["code"])) for row in rows]


def chain_break(changes: list[dict[str, Any]]) -> bool:
    """True when a parsed change does not start where the last one ended."""
    previous_new: int | None = None
    previous_at: str | None = None
    for change in changes:
        if not change["parsed"]:
            return True
        if previous_new is not None and change["old_daily_rate_cents"] != previous_new:
            return True
        if previous_at is not None and str(change["changed_at"]) < previous_at:
            return True
        previous_new = int(change["new_daily_rate_cents"])
        previous_at = str(change["changed_at"])
    return False


def require_sound_history(changes: list[dict[str, Any]], asset_code: str) -> None:
    if chain_break(changes):
        raise StateError(
            f"rate history for asset {asset_code!r} contains an unreadable or "
            "out-of-sequence record; reconcile the register before relying on it",
            code="rate_history_corrupt",
        )
