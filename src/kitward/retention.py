"""Data retention: what is old, what could be archived, one safe purge.

The report is read-only. A row is an archive candidate only when its
relevant instant is strictly before the caller's cutoff; a row exactly
at the cutoff is kept, so back-to-back cutoffs never double count and
moving the cutoff forward is the only way a row becomes a candidate.

Each section ages by the instant that makes the row old:

- ``audit_log`` by ``created_at``. Candidates are reported, never
  purged here: the audit trail is evidence, and removing it is an
  operator decision outside this module.
- ``notifications`` by ``created_at``. Only a notification that was
  both created and read before the cutoff is purgeable; an unread
  notification is kept however old it is, and one read only recently
  is kept until it has been read for a while too.
- cancelled ``reservations`` by ``ends_at``: the booked window, not
  the day the booking was typed in, decides when it is history.
- ``rentals`` by ``returned_at``. A rental still out is never a
  candidate, however long it has been out.

Ages are measured at the cutoff, so the same database and cutoff
always produce the same report. ``oldest_age_seconds`` is exact and
signed: negative when even the oldest row is younger than the cutoff.

:func:`purge_notifications` is the one destructive operation. It
refuses a cutoff less than :data:`MIN_NOTIFICATION_RETENTION_DAYS`
before ``now`` so a mistyped recent date cannot wipe the inbox, and
it deletes exactly the purgeable set the report names, in one
transaction with an audit row.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from kitward.errors import StateError, ValidationError
from kitward.reports import Instant, _instant_text
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_actor

MIN_NOTIFICATION_RETENTION_DAYS = 30


def _age(cutoff: datetime, oldest_at: str | None) -> dict[str, Any]:
    if oldest_at is None:
        return {"oldest_at": None, "oldest_age_seconds": None, "oldest_age_days": None}
    seconds = int((cutoff - parse_instant(oldest_at)).total_seconds())
    return {
        "oldest_at": oldest_at,
        "oldest_age_seconds": seconds,
        # Whole days of age, floored toward negative infinity so a row
        # one second younger than a day old is not yet a day old.
        "oldest_age_days": seconds // 86400,
    }


def _section(
    store: Store,
    cutoff: datetime,
    cutoff_text: str,
    *,
    total_sql: str,
    before_sql: str,
    oldest_sql: str,
    newest_sql: str,
    candidate_sql: str,
    candidate_params: tuple[str, ...] | None = None,
) -> tuple[dict[str, Any], list[int]]:
    total_row = store.fetch_one(total_sql)
    before_row = store.fetch_one(before_sql, (cutoff_text,))
    assert total_row is not None and before_row is not None
    total = int(total_row["n"])
    before = int(before_row["n"])
    oldest = store.fetch_one(oldest_sql)
    newest = store.fetch_one(newest_sql)
    params = (cutoff_text,) if candidate_params is None else candidate_params
    candidates = [int(row["id"]) for row in store.fetch_all(candidate_sql, params)]
    section: dict[str, Any] = {
        "total": total,
        "before_cutoff": before,
        "at_or_after_cutoff": total - before,
        **_age(cutoff, oldest["at"] if oldest else None),
        "newest_at": newest["at"] if newest else None,
        "candidate_count": len(candidates),
    }
    return section, candidates


def retention_report(store: Store, cutoff: Instant) -> dict[str, Any]:
    """Counts, ages and exact archive candidate ids at ``cutoff``.

    Read-only: nothing is deleted, archived or audited. Candidate id
    lists are oldest first (by id, which follows insertion order).
    """
    moment, cutoff_text = _instant_text(cutoff, field="cutoff")

    audit, audit_ids = _section(
        store,
        moment,
        cutoff_text,
        total_sql="SELECT COUNT(*) AS n FROM audit_log",
        before_sql="SELECT COUNT(*) AS n FROM audit_log WHERE created_at < ?",
        oldest_sql="SELECT MIN(created_at) AS at FROM audit_log",
        newest_sql="SELECT MAX(created_at) AS at FROM audit_log",
        candidate_sql="SELECT id FROM audit_log WHERE created_at < ? ORDER BY id",
    )

    notifications, notification_ids = _section(
        store,
        moment,
        cutoff_text,
        total_sql="SELECT COUNT(*) AS n FROM notifications",
        before_sql="SELECT COUNT(*) AS n FROM notifications WHERE created_at < ?",
        oldest_sql="SELECT MIN(created_at) AS at FROM notifications",
        newest_sql="SELECT MAX(created_at) AS at FROM notifications",
        candidate_sql=(
            "SELECT id FROM notifications "
            "WHERE read_at IS NOT NULL AND created_at < ? AND read_at < ? ORDER BY id"
        ),
        candidate_params=(cutoff_text, cutoff_text),
    )
    read_row = store.fetch_one(
        "SELECT "
        "COALESCE(SUM(read_at IS NOT NULL), 0) AS read_count, "
        "COALESCE(SUM(read_at IS NULL), 0) AS unread_count, "
        "COALESCE(SUM(read_at IS NULL AND created_at < ?), 0) AS unread_before, "
        "MIN(CASE WHEN read_at IS NULL THEN created_at END) AS oldest_unread_at "
        "FROM notifications",
        (cutoff_text,),
    )
    assert read_row is not None  # aggregate without GROUP BY always returns a row
    notifications.update(
        {
            "read": int(read_row["read_count"]),
            "unread": int(read_row["unread_count"]),
            # Purgeable is narrower than read-and-old: the read itself
            # must also predate the cutoff.
            "purgeable": len(notification_ids),
            "unread_before_cutoff": int(read_row["unread_before"]),
            "oldest_unread_at": read_row["oldest_unread_at"],
        }
    )

    cancelled, cancelled_ids = _section(
        store,
        moment,
        cutoff_text,
        total_sql="SELECT COUNT(*) AS n FROM reservations WHERE status = 'cancelled'",
        before_sql=(
            "SELECT COUNT(*) AS n FROM reservations WHERE status = 'cancelled' AND ends_at < ?"
        ),
        oldest_sql=("SELECT MIN(ends_at) AS at FROM reservations WHERE status = 'cancelled'"),
        newest_sql=("SELECT MAX(ends_at) AS at FROM reservations WHERE status = 'cancelled'"),
        candidate_sql=(
            "SELECT id FROM reservations WHERE status = 'cancelled' AND ends_at < ? ORDER BY id"
        ),
    )

    rentals, rental_ids = _section(
        store,
        moment,
        cutoff_text,
        total_sql="SELECT COUNT(*) AS n FROM rentals WHERE status = 'returned'",
        before_sql=(
            "SELECT COUNT(*) AS n FROM rentals WHERE status = 'returned' AND returned_at < ?"
        ),
        oldest_sql=("SELECT MIN(returned_at) AS at FROM rentals WHERE status = 'returned'"),
        newest_sql=("SELECT MAX(returned_at) AS at FROM rentals WHERE status = 'returned'"),
        candidate_sql=(
            "SELECT id FROM rentals WHERE status = 'returned' AND returned_at < ? ORDER BY id"
        ),
    )
    out_row = store.fetch_one(
        "SELECT COUNT(*) AS n, MIN(checked_out_at) AS oldest_out_at "
        "FROM rentals WHERE status = 'out'"
    )
    assert out_row is not None
    # The section totals count returned rentals only, the population
    # that can age into candidates; rentals still out are reported
    # alongside and never enter the candidate arithmetic.
    rentals.update(
        {
            "returned": rentals["total"],
            "out": int(out_row["n"]),
            "all_rentals": rentals["total"] + int(out_row["n"]),
            "oldest_out_at": out_row["oldest_out_at"],
        }
    )

    candidates = {
        "audit_log": audit_ids,
        "notifications": notification_ids,
        "cancelled_reservations": cancelled_ids,
        "returned_rentals": rental_ids,
    }
    return {
        "cutoff": cutoff_text,
        "audit_log": audit,
        "notifications": notifications,
        "cancelled_reservations": cancelled,
        "rentals": rentals,
        "archive_candidates": candidates,
        "candidate_counts": {name: len(ids) for name, ids in candidates.items()},
        "total_candidates": sum(len(ids) for ids in candidates.values()),
    }


def purge_notifications(
    store: Store,
    actor: str,
    before: Instant,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete read notifications created and read before ``before``.

    Refused, deleting nothing, when ``before`` is less than
    :data:`MIN_NOTIFICATION_RETENTION_DAYS` before ``now`` (the real
    clock unless supplied): a recent cutoff is treated as a mistake,
    not an instruction. Unread notifications and ones read at or
    after the cutoff are always kept. The deletion and its audit row
    commit together or not at all.
    """
    checked_actor = require_actor(actor)
    moment, before_text = _instant_text(before, field="before")
    reference = utc_now() if now is None else now
    if reference.tzinfo is None:
        raise ValidationError("now needs an explicit offset", code="bad_time")
    earliest_allowed = reference - timedelta(days=MIN_NOTIFICATION_RETENTION_DAYS)
    if moment > earliest_allowed:
        raise StateError(
            f"refusing to purge notifications before {before_text}: the cutoff must be "
            f"at least {MIN_NOTIFICATION_RETENTION_DAYS} days before "
            f"{format_instant(reference)}",
            code="retention_too_recent",
        )
    with store.transaction() as conn:
        ids = [
            int(row["id"])
            for row in store.fetch_all(
                "SELECT id FROM notifications "
                "WHERE read_at IS NOT NULL AND created_at < ? AND read_at < ? ORDER BY id",
                (before_text, before_text),
            )
        ]
        if ids:
            conn.execute(
                "DELETE FROM notifications "
                "WHERE read_at IS NOT NULL AND created_at < ? AND read_at < ?",
                (before_text, before_text),
            )
        store.audit(
            checked_actor,
            "notification.purge",
            "notification",
            None,
            f"purged {len(ids)} read notifications created and read before {before_text}",
        )
    return {
        "before": before_text,
        "purged": len(ids),
        "notification_ids": ids,
        "minimum_retention_days": MIN_NOTIFICATION_RETENTION_DAYS,
    }
