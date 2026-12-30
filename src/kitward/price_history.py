"""Daily-rate change history for assets, recorded in the audit log.

There is no rate-history table and no registry function that updates an
asset's daily rate, so :func:`record_rate_change` does both halves in
one write transaction: it updates ``assets.daily_rate_cents`` and
appends an audit marker (action :data:`RATE_CHANGE_ACTION` on the
asset) whose JSON detail carries the old rate, the new rate, the
reason and the instant the change takes effect. Either both land or
neither does, so the register and its history cannot disagree about a
change made through this module.

:func:`rate_history` rebuilds the exact timeline from those markers:
the initial rate (the first change's old rate, or the current rate
when nothing was ever recorded) effective from registration, then one
period per change. :func:`rate_at` answers which rate was in force at
an instant; a change is in force from its effective instant inclusive
until the next change, and two changes at the same instant resolve to
the later-recorded one. Existing reservations are untouched: they
snapshot rates at booking time, so a change only prices new work.

Limits, stated plainly: this is a marker convention over the audit
log, not a table, and the database file remains the security
boundary. A rate edited outside this module (direct SQL, a future
import path) leaves no marker; that drift is detected, not hidden --
history reports ``consistent`` false, :func:`rate_at` answers the
current rate flagged ``current_unrecorded`` for instants after the
last recorded change, and recording a further change is refused
until the register is reconciled, because the instant the drift
happened is unknowable and inventing one would falsify the timeline.
An unparseable marker likewise refuses recording and reconstruction
rather than guessing. Changes cannot take effect in the future or
before the previous change, since the register holds one current
rate and a future-dated marker would make it lie about today.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from kitward import ledger
from kitward.asset_report_support import asset_row
from kitward.errors import StateError, ValidationError
from kitward.money import require_cents
from kitward.price_history_markers import RATE_CHANGE_ACTION
from kitward.price_history_markers import chain_break as _chain_break
from kitward.price_history_markers import changes as _changes
from kitward.price_history_markers import instant as _instant
from kitward.price_history_markers import parse_marker as _parse_marker
from kitward.price_history_markers import (
    require_sound_history as _require_sound_history,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_actor, require_text

__all__ = [
    "RATE_CHANGE_ACTION",
    "_chain_break",
    "_parse_marker",
    "rate_at",
    "rate_history",
    "record_rate_change",
]


def _asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return asset_row(
        store,
        asset_code,
        "SELECT id, code, name, status, daily_rate_cents, created_at FROM assets WHERE code = ?",
    )


def record_rate_change(
    store: Store,
    actor: str,
    asset_code: str,
    new_daily_rate_cents: int,
    reason: str,
    *,
    at: datetime | str | None = None,
) -> dict[str, Any]:
    """Change an asset's daily rate and record why, atomically.

    ``at`` is the instant the new rate takes effect (default: now);
    it may be backdated to correct a late-recorded change, but never
    before registration, before the previous change, or into the
    future. A change to the rate already in force is refused rather
    than recorded as noise, as are changes for retired or lost
    assets, whose rate no longer prices anything.
    """
    actor = require_actor(actor)
    cleaned_reason = require_text(reason, field="reason", max_length=500)
    new_rate = ledger.require_storable_cents(
        require_cents(new_daily_rate_cents, field="daily rate", minimum=0),
        field="daily rate",
    )
    effective = utc_now().replace(microsecond=0) if at is None else _instant(at, field="at")
    if effective > utc_now():
        raise ValidationError("a rate change cannot take effect in the future", code="bad_time")
    with store.transaction() as conn:
        asset = _asset_row(store, asset_code)
        code = str(asset["code"])
        status = str(asset["status"])
        if status in ("retired", "lost"):
            raise StateError(
                f"asset {code!r} is {status}; its rate no longer prices anything",
                code=f"asset_{status}",
            )
        registered_at = parse_instant(str(asset["created_at"]), field="created_at")
        if effective < registered_at:
            raise ValidationError(
                f"rate change at {format_instant(effective)} predates registration "
                f"of asset {code!r} at {asset['created_at']}",
                code="bad_time",
            )
        changes = _changes(store, asset)
        _require_sound_history(changes, code)
        current = int(asset["daily_rate_cents"])
        if changes and current != int(changes[-1]["new_daily_rate_cents"]):
            raise StateError(
                f"current rate for asset {code!r} is {current} cents but the last "
                f"recorded change set {changes[-1]['new_daily_rate_cents']} cents; "
                "the register was edited outside rate history",
                code="rate_history_drift",
            )
        if changes and format_instant(effective) < str(changes[-1]["changed_at"]):
            raise ValidationError(
                f"rate change at {format_instant(effective)} predates the previous "
                f"change at {changes[-1]['changed_at']}",
                code="bad_time",
            )
        if new_rate == current:
            raise StateError(
                f"asset {code!r} already rents at {current} cents per day",
                code="rate_unchanged",
            )
        conn.execute("UPDATE assets SET daily_rate_cents = ? WHERE id = ?", (new_rate, asset["id"]))
        detail = json.dumps(
            {
                "asset_code": code,
                "old_daily_rate_cents": current,
                "new_daily_rate_cents": new_rate,
                "reason": cleaned_reason,
                "changed_at": format_instant(effective),
            },
            sort_keys=True,
        )
        store.audit(actor, RATE_CHANGE_ACTION, "asset", int(asset["id"]), detail)
        marker = store.fetch_one(
            "SELECT id, created_at FROM audit_log WHERE entity = 'asset' "
            "AND entity_id = ? AND action = ? ORDER BY id DESC LIMIT 1",
            (asset["id"], RATE_CHANGE_ACTION),
        )
        assert marker is not None  # the row just written, inside this transaction
        return {
            "id": int(marker["id"]),
            "asset_code": code,
            "actor": actor,
            "old_daily_rate_cents": current,
            "new_daily_rate_cents": new_rate,
            "delta_cents": new_rate - current,
            "reason": cleaned_reason,
            "changed_at": format_instant(effective),
            "recorded_at": marker["created_at"],
            "current_daily_rate_cents": new_rate,
        }


def rate_history(store: Store, asset_code: str) -> dict[str, Any]:
    """The exact rate timeline for one asset, oldest first. Read-only.

    ``periods`` tiles the asset's life from registration: the initial
    rate, then one period per recorded change, each ending where the
    next begins. ``consistent`` is false when a marker is unreadable,
    the chain breaks, or the current rate no longer matches the last
    recorded change (an edit outside this module).
    """
    asset = _asset_row(store, asset_code)
    changes = _changes(store, asset)
    current = int(asset["daily_rate_cents"])
    sound = not _chain_break(changes)
    initial = int(changes[0]["old_daily_rate_cents"]) if changes and sound else current
    consistent = sound and (not changes or current == int(changes[-1]["new_daily_rate_cents"]))
    periods: list[dict[str, Any]] = []
    if sound:
        starts = [str(asset["created_at"])] + [str(c["changed_at"]) for c in changes]
        rates = [initial] + [int(c["new_daily_rate_cents"]) for c in changes]
        sources = ["initial"] + ["rate_change"] * len(changes)
        change_ids: list[int | None] = [None] + [int(c["id"]) for c in changes]
        for index, (start, rate, source, change_id) in enumerate(
            zip(starts, rates, sources, change_ids, strict=True)
        ):
            periods.append(
                {
                    "daily_rate_cents": rate,
                    "effective_from": start,
                    "effective_until": starts[index + 1] if index + 1 < len(starts) else None,
                    "source": source,
                    "change_id": change_id,
                }
            )
    return {
        "asset_code": asset["code"],
        "registered_at": asset["created_at"],
        "initial_daily_rate_cents": initial,
        "current_daily_rate_cents": current,
        "consistent": consistent,
        "change_count": len(changes),
        "changes": changes,
        "periods": periods,
    }


def rate_at(store: Store, asset_code: str, at: datetime | str) -> dict[str, Any]:
    """The daily rate in force for one asset at one instant. Read-only.

    A change applies from its effective instant inclusive. Instants
    before registration are refused: the asset had no rate then.
    After the last recorded change the answer is that change's rate,
    unless the register has since been edited outside this module,
    in which case the current rate is returned flagged
    ``current_unrecorded`` with no claimed start instant.
    """
    moment = _instant(at, field="at")
    asset = _asset_row(store, asset_code)
    code = str(asset["code"])
    if moment < parse_instant(str(asset["created_at"]), field="created_at"):
        raise StateError(
            f"asset {code!r} was not registered until {asset['created_at']}",
            code="before_registration",
        )
    changes = _changes(store, asset)
    _require_sound_history(changes, code)
    stamp = format_instant(moment)
    current = int(asset["daily_rate_cents"])
    if changes and stamp >= str(changes[-1]["changed_at"]):
        last = changes[-1]
        if current != int(last["new_daily_rate_cents"]):
            return {
                "asset_code": code,
                "at": stamp,
                "daily_rate_cents": current,
                "source": "current_unrecorded",
                "change_id": None,
                "effective_from": None,
                "effective_until": None,
            }
    history = rate_history(store, code)
    for period in history["periods"]:
        until = period["effective_until"]
        if period["effective_from"] <= stamp and (until is None or stamp < until):
            return {
                "asset_code": code,
                "at": stamp,
                "daily_rate_cents": period["daily_rate_cents"],
                "source": period["source"],
                "change_id": period["change_id"],
                "effective_from": period["effective_from"],
                "effective_until": until,
            }
    # Registration and the periods tile every instant from registration
    # onward, so reaching here means the stored created_at is malformed.
    raise StateError(  # pragma: no cover
        f"rate timeline for asset {code!r} does not cover {stamp}",
        code="rate_history_corrupt",
    )
