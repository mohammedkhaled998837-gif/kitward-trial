"""Operator activity: who did what, counted from the audit log.

Every mutation Kitward makes is attributed in ``audit_log`` with an
actor, an action, an entity and the instant it was recorded. This
report turns that log into exact activity counts: by actor, by
action, by entity and by UTC day, plus the actor/action and
actor/day cross-counts, so questions like "how much did each
operator do last week, and on which days" have a precise answer
instead of a scroll through raw audit rows.

The window is half-open, ``[starts_at, ends_at)``; either bound may
be omitted for an open-ended report. An event recorded exactly at
``ends_at`` belongs to the next window, never to both. When both
bounds are given and they touch at most 366 UTC dates, ``by_day``
is zero-filled for every date the window touches, so quiet days are
visible as zeros rather than missing; wider or open-ended windows
list only days with activity (``days_zero_filled`` says which).
Partial first and last days are still one row each: the counts are
the events inside the window, not a pro-rated estimate.

Filters narrow the counted events before any aggregation: ``actor``
(exact attribution text), ``action`` and ``entity``. An ``actor``
filter naming neither an actor present in the audit log nor a
registered operator is ``actor_not_found`` rather than an empty
report, matching the unknown-filter behaviour of the other reports;
a registered operator with no recorded activity answers with exact
zeros. Action and entity are open sets, so an unmatched action or
entity filter is simply an empty answer.

Each actor row says whether the attribution matches a registered
operator (``registered`` plus the operator's code, name, role and
active flag). That is a registry lookup, not proof of identity:
outside strict operator mode the actor is claimed attribution, and
this report counts what the log claims, exactly as recorded.

Honest limits. Rows that cannot be read as recorded events — a
blank actor, action or entity, a non-integer entity id, or a
``created_at`` that is not canonical UTC second-precision text —
can only arise from direct database writes. They are counted in
``unreadable_records`` and excluded from every count, never guessed
at or silently repaired. Because such a row cannot be placed in
time, it is counted whenever it matches the actor/action/entity
filters, whether or not it would have fallen inside the window.
Shares are percentages of the counted events, rounded half-up to
two decimals from the exact fraction; they may therefore sum to
99.99 or 100.01, while the underlying counts always reconcile
exactly across every breakdown.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.operator_activity_breakdown import by_action as _by_action
from kitward.operator_activity_breakdown import by_actor as _by_actor
from kitward.operator_activity_breakdown import by_actor_action as _by_actor_action
from kitward.operator_activity_breakdown import by_actor_day as _by_actor_day
from kitward.operator_activity_breakdown import by_day as _by_day
from kitward.operator_activity_breakdown import by_entity as _by_entity
from kitward.operator_activity_breakdown import distinct as _distinct
from kitward.operator_activity_breakdown import span as _span
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.validation import require_text

Instant = datetime | str

__all__ = ["Instant", "operator_activity", "operator_activity_rows"]


def _bound(value: Instant | None, *, field: str) -> datetime | None:
    if value is None:
        return None
    # parse_instant truncates fractional seconds in text; refuse them
    # first so the truncation can never move an event across a bound.
    if isinstance(value, str) and "." in value:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return markers.stored_moment(value, field=field)


def _filter(value: str | None, *, field: str) -> str | None:
    if value is None:
        return None
    return require_text(value, field=field, max_length=120)


def _event(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """One audit row as a countable event, or ``None`` when unreadable."""
    actor, action, entity = row["actor"], row["action"], row["entity"]
    if not all(isinstance(text, str) and text.strip() for text in (actor, action, entity)):
        return None
    entity_id = row["entity_id"]
    if entity_id is not None and (isinstance(entity_id, bool) or not isinstance(entity_id, int)):
        return None
    created_at = row["created_at"]
    if not isinstance(created_at, str):
        return None
    try:
        moment = parse_instant(created_at, field="created_at")
    except ValidationError:
        return None
    # Only the canonical stored form counts: an offset or fractional
    # spelling is not something the audit writer produces, and
    # truncating it could move the event across a window bound.
    if format_instant(moment) != created_at:
        return None
    return {
        "actor": actor,
        "action": action,
        "entity": entity,
        "entity_id": entity_id,
        "at": moment,
        "date": moment.date().isoformat(),
    }


def _operators(store: Store) -> dict[str, dict[str, Any]]:
    rows = store.fetch_all("SELECT code, name, role, active FROM operators ORDER BY code")
    return {
        str(row["code"]): {
            "code": row["code"],
            "name": row["name"],
            "role": row["role"],
            "active": bool(row["active"]),
        }
        for row in rows
    }


def _actor_filter(store: Store, actor: str | None, operators: Mapping[str, Any]) -> None:
    if actor is None or actor in operators:
        return
    row = store.fetch_one("SELECT 1 AS present FROM audit_log WHERE actor = ? LIMIT 1", (actor,))
    if row is None:
        raise NotFoundError(f"no activity or operator named {actor!r}", code="actor_not_found")


def operator_activity(
    store: Store,
    starts_at: Instant | None = None,
    ends_at: Instant | None = None,
    *,
    actor: str | None = None,
    action: str | None = None,
    entity: str | None = None,
) -> dict[str, Any]:
    """Exact audit-log activity counts by actor, action, entity and day.

    Read-only. The window is half-open ``[starts_at, ends_at)`` with
    either bound optional; bounds are aware datetimes or ISO-8601
    text with an explicit offset, fractional seconds refused
    (``bad_time``), a reversed or empty window ``bad_window``. The
    ``actor``/``action``/``entity`` filters are exact matches applied
    before counting; an actor naming neither recorded activity nor a
    registered operator is ``actor_not_found``. See the module
    docstring for zero-filled days, registry matching and the
    unreadable-row rule.
    """
    start = _bound(starts_at, field="starts_at")
    end = _bound(ends_at, field="ends_at")
    if start is not None and end is not None:
        require_window(start, end, field="activity window")
    actor_filter = _filter(actor, field="actor")
    action_filter = _filter(action, field="action")
    entity_filter = _filter(entity, field="entity")
    operators = _operators(store)
    _actor_filter(store, actor_filter, operators)

    rows = store.fetch_all(
        "SELECT id, actor, action, entity, entity_id, created_at FROM audit_log "
        "WHERE (? IS NULL OR actor = ?) AND (? IS NULL OR action = ?) "
        "AND (? IS NULL OR entity = ?) ORDER BY id",
        (
            actor_filter,
            actor_filter,
            action_filter,
            action_filter,
            entity_filter,
            entity_filter,
        ),
    )
    events: list[dict[str, Any]] = []
    unreadable = 0
    for row in rows:
        event = _event(row)
        if event is None:
            unreadable += 1
            continue
        if start is not None and event["at"] < start:
            continue
        if end is not None and event["at"] >= end:
            continue
        events.append(event)

    total = len(events)
    first_at, last_at = _span(events)
    by_actor = _by_actor(events, operators, total)
    by_day, zero_filled = _by_day(events, start, end)
    return {
        "starts_at": format_instant(start) if start is not None else None,
        "ends_at": format_instant(end) if end is not None else None,
        "filters": {
            "actor": actor_filter,
            "action": action_filter,
            "entity": entity_filter,
        },
        "days_zero_filled": zero_filled,
        "unreadable_records": unreadable,
        "totals": {
            "event_count": total,
            "actor_count": len(by_actor),
            "registered_actor_count": sum(1 for row in by_actor if row["registered"]),
            "unregistered_actor_count": sum(1 for row in by_actor if not row["registered"]),
            "action_count": _distinct(events, "action"),
            "entity_count": _distinct(events, "entity"),
            "day_count": _distinct(events, "date"),
            "first_at": first_at,
            "last_at": last_at,
        },
        "by_actor": by_actor,
        "by_action": _by_action(events, total),
        "by_entity": _by_entity(events, total),
        "by_day": by_day,
        "by_actor_action": _by_actor_action(events),
        "by_actor_day": _by_actor_day(events),
    }


def operator_activity_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat actor/day rows for CSV/table rendering, one per active day."""
    entries = report.get("by_actor_day") if isinstance(report, Mapping) else None
    if not isinstance(entries, list) or any(
        not isinstance(entry, Mapping) or not {"actor", "date", "event_count"} <= set(entry)
        for entry in entries
    ):
        raise ValidationError("expected an operator activity report", code="bad_report")
    return [
        {
            "actor": entry["actor"],
            "date": entry["date"],
            "event_count": entry["event_count"],
        }
        for entry in entries
    ]
