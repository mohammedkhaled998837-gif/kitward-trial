"""Asset insurance register, recorded as audit markers without a table.

Each policy is one audit row on the asset under
``insurance.policy_recorded``, its detail JSON carrying insurer,
policy number, premium and excess in exact cents, and the cover
window. Windows are half-open ``[starts_at, ends_at)`` like every
other window in Kitward, so a renewal starting the instant the old
policy ends touches rather than overlaps, and an asset is covered at
its start instant but not at its end instant. Two policies for one
asset may never overlap: recording one that does is refused inside
the write transaction, so the register can always answer "which
policy covers this asset at this instant" with at most one policy.

State is a marker convention over the audit log, not a table. The
database file is the security boundary, but through the API only
this module writes the action. A marker whose detail cannot be read
back as a well-formed policy is never guessed at: it is counted as
unreadable in listings, and recording or coverage checks for that
asset refuse rather than risk a hidden overlap or a false answer.

Limits: a policy number is not unique — a fleet policy legitimately
covers many assets under one number, and a renewal may reuse it, so
identity is asset plus window. Premiums are recorded, not collected
or apportioned; there is no cancellation or endorsement step, so a
corrected policy is a new record only where it does not overlap the
old one. Cover is whatever the register says: recording a policy
for a retired or lost asset is allowed, because the register's job
is to state what was bought, not to judge whether it should have
been.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from kitward.errors import ConflictError, ValidationError
from kitward.insurance_records import MAX_WITHIN_DAYS, POLICY_ACTION
from kitward.insurance_records import asset as _asset_row
from kitward.insurance_records import moment as _moment
from kitward.insurance_records import policies as _policies
from kitward.insurance_records import public as _public
from kitward.insurance_records import refuse_unreadable as _refuse_unreadable
from kitward.markers import Instant, checked_cents, write_marker
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, overlaps, require_window
from kitward.validation import require_actor, require_int, require_text

__all__ = [
    "MAX_WITHIN_DAYS",
    "POLICY_ACTION",
    "_policies",
    "coverage_check",
    "expiring_policies",
    "list_policies",
    "record_policy",
]


def record_policy(
    store: Store,
    actor: str,
    asset_code: str,
    insurer: str,
    policy_number: str,
    premium_cents: int,
    starts_at: Instant,
    ends_at: Instant,
    excess_cents: int,
) -> dict[str, Any]:
    """Record one policy for an asset; overlapping cover is refused.

    The window is half-open, so a renewal may start exactly when the
    previous policy ends. Premium and excess are exact non-negative
    cents within the storable bound. A refusal writes nothing.
    """
    actor = require_actor(actor)
    insurer = require_text(insurer, field="insurer", max_length=200)
    policy_number = require_text(policy_number, field="policy_number", max_length=100)
    premium = checked_cents(premium_cents, field="premium_cents")
    excess = checked_cents(excess_cents, field="excess_cents")
    starts = _moment(starts_at, field="starts_at")
    ends = _moment(ends_at, field="ends_at")
    require_window(starts, ends, field="policy window")
    detail = {
        "insurer": insurer,
        "policy_number": policy_number,
        "premium_cents": premium,
        "excess_cents": excess,
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
    }
    with store.transaction():
        asset = _asset_row(store, asset_code)
        existing, unreadable = _policies(store, int(asset["id"]))
        _refuse_unreadable(asset, unreadable)
        for policy in existing:
            if overlaps(starts, ends, policy["_starts"], policy["_ends"]):
                raise ConflictError(
                    f"asset {asset['code']!r} is already insured by "
                    f"{policy['insurer']!r} policy {policy['policy_number']!r} "
                    f"from {policy['starts_at']} to {policy['ends_at']}",
                    code="insurance_overlap",
                )
        write_marker(store, actor, POLICY_ACTION, "asset", int(asset["id"]), detail)
        row = store.fetch_one(
            "SELECT id, created_at FROM audit_log WHERE entity = 'asset' "
            "AND entity_id = ? AND action = ? ORDER BY id DESC LIMIT 1",
            (int(asset["id"]), POLICY_ACTION),
        )
        assert row is not None  # the row just written, inside its transaction
        recorded = {
            "audit_id": int(row["id"]),
            "asset_code": asset["code"],
            "asset_name": asset["name"],
            "depot_code": asset["depot_code"],
            "asset_status": asset["status"],
            **detail,
            "recorded_by": actor,
            "recorded_at": row["created_at"],
            "_starts": starts,
            "_ends": ends,
        }
        return _public(recorded, as_of=utc_now())


def list_policies(
    store: Store,
    asset_code: str | None = None,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """Recorded policies, optionally for one asset, state judged at ``as_of``.

    Ordered by asset then window start. Unreadable markers are
    counted, never listed as policies.
    """
    moment = _moment(as_of, field="as_of")
    asset_id: int | None = None
    if asset_code is not None:
        asset_id = int(_asset_row(store, asset_code)["id"])
    policies, unreadable = _policies(store, asset_id)
    return {
        "as_of": format_instant(moment),
        "policies": [_public(policy, as_of=moment) for policy in policies],
        "unreadable_records": len(unreadable),
    }


def expiring_policies(
    store: Store,
    as_of: Instant | None,
    within_days: int,
) -> dict[str, Any]:
    """Policies in force at ``as_of`` that end within ``within_days``.

    A policy ending exactly at the horizon is included; one that has
    already ended, or has not started yet, is not expiring — it is
    expired or upcoming, and :func:`list_policies` says so.
    ``days_remaining`` is exact: whole days plus the leftover seconds,
    never rounded up into comfort.
    """
    moment = _moment(as_of, field="as_of")
    days = require_int(within_days, field="within_days", minimum=0, maximum=MAX_WITHIN_DAYS)
    try:
        horizon = moment + timedelta(days=days)
    except OverflowError as exc:
        # as_of near 9999-12-31 has no representable horizon; refuse
        # typed rather than crash on the date arithmetic.
        raise ValidationError(
            "as_of plus within_days is beyond the last representable instant",
            code="bad_time",
        ) from exc
    policies, unreadable = _policies(store)
    expiring: list[dict[str, Any]] = []
    for policy in policies:
        if policy["_starts"] <= moment < policy["_ends"] <= horizon:
            remaining = policy["_ends"] - moment
            expiring.append(
                _public(policy, as_of=moment)
                | {
                    "days_remaining": remaining.days,
                    "seconds_remaining": int(remaining.total_seconds()),
                }
            )
    expiring.sort(key=lambda p: (str(p["ends_at"]), str(p["asset_code"])))
    return {
        "as_of": format_instant(moment),
        "within_days": days,
        "policies": expiring,
        "unreadable_records": len(unreadable),
    }


def coverage_check(store: Store, asset_code: str, at: Instant | None = None) -> dict[str, Any]:
    """Whether an asset is covered at one instant, and by which policy.

    Half-open: covered at the start instant, not at the end. When
    uncovered, the next policy to start (if any) is named so a gap
    with a renewal already recorded reads differently from a gap
    with nothing coming.
    """
    moment = _moment(at, field="at")
    asset = _asset_row(store, asset_code)
    policies, unreadable = _policies(store, int(asset["id"]))
    _refuse_unreadable(asset, unreadable)
    covering = next(
        (p for p in policies if p["_starts"] <= moment < p["_ends"]),
        None,
    )
    upcoming = next((p for p in policies if p["_starts"] > moment), None)
    return {
        "asset_code": asset["code"],
        "asset_name": asset["name"],
        "depot_code": asset["depot_code"],
        "asset_status": asset["status"],
        "at": format_instant(moment),
        "covered": covering is not None,
        "policy": _public(covering, as_of=moment) if covering is not None else None,
        "next_policy_starts_at": upcoming["starts_at"] if upcoming is not None else None,
    }
