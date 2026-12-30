"""Notification digest: every unread notification, grouped for action.

The per-customer inbox in :mod:`kitward.notifications` answers "what
has this customer not seen?". The digest answers the operator's
question instead: "what is unread anywhere, whose is it, and what
kind of thing is it?" — one read-only pass over the unread rows,
grouped both ways so the same digest can be worked customer by
customer or kind by kind without recounting.

Grouping rules, all deterministic:

- Notifications inside every group are oldest first, ``created_at``
  then ``id``, matching the inbox listing.
- Customers are ordered by customer code; kinds by kind name. The
  digest never reorders by size, so two runs over the same inbox
  diff cleanly.
- Only unread rows appear. A read notification is history, and
  including it would make the counts disagree with the inbox's
  ``unread_only`` listing.

:func:`mark_digest_read` is the write half: hand it the ids a digest
(or any selection) produced and exactly those transitions happen, in
one transaction. An unknown id refuses the whole batch and marks
nothing, because silently marking the rest would leave the caller
believing a digest was cleared when part of it never existed.
Already-read ids are not an error — a digest goes stale the moment
somebody opens an inbox — they are reported separately and keep
their first read time, exactly as the single-notification mark does.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import require_actor, require_code, require_int, require_text

# A digest is a working list, not a bulk-import channel; the same cap
# the other id selections in the codebase use.
MAX_DIGEST_IDS = 1000
_MAX_ID = 2**63 - 1

_UNREAD_SELECT = (
    "SELECT n.id, c.code AS customer_code, c.name AS customer_name, "
    "n.kind, n.message, n.created_at, n.read_at "
    "FROM notifications AS n "
    "JOIN customers AS c ON c.id = n.customer_id "
    "WHERE n.read_at IS NULL "
)


def _checked_kind(kind: str | None) -> str | None:
    if kind is None:
        return None
    # Kind is open text in the schema, so any non-blank kind may be
    # filtered on; an unknown one simply matches nothing.
    return require_text(kind, field="kind", max_length=64)


def _customer_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        code = str(row["customer_code"])
        group = groups.get(code)
        if group is None:
            group = {
                "customer_code": code,
                "customer_name": row["customer_name"],
                "count": 0,
                "ids": [],
                "oldest_at": row["created_at"],
                "newest_at": row["created_at"],
                "kinds": [],
                "notifications": [],
            }
            groups[code] = group
        group["count"] += 1
        group["ids"].append(int(row["id"]))
        group["newest_at"] = row["created_at"]
        group["notifications"].append(row)
        kind_rows = {entry["kind"]: entry for entry in group["kinds"]}
        entry = kind_rows.get(row["kind"])
        if entry is None:
            entry = {"kind": row["kind"], "count": 0, "ids": []}
            group["kinds"].append(entry)
        entry["count"] += 1
        entry["ids"].append(int(row["id"]))
    result = [groups[code] for code in sorted(groups)]
    for group in result:
        group["kinds"].sort(key=lambda entry: str(entry["kind"]))
    return result


def _kind_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind = str(row["kind"])
        group = groups.get(kind)
        if group is None:
            group = {
                "kind": kind,
                "count": 0,
                "ids": [],
                "customer_codes": [],
                "oldest_at": row["created_at"],
                "newest_at": row["created_at"],
            }
            groups[kind] = group
        group["count"] += 1
        group["ids"].append(int(row["id"]))
        group["newest_at"] = row["created_at"]
        if row["customer_code"] not in group["customer_codes"]:
            group["customer_codes"].append(row["customer_code"])
    result = [groups[kind] for kind in sorted(groups)]
    for group in result:
        group["customer_codes"].sort()
    return result


def unread_digest(
    store: Store,
    *,
    customer_code: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """All unread notifications, grouped by customer and by kind.

    Read-only. ``customer_code`` narrows the digest to one customer,
    who must exist — a mistyped code returning an empty digest would
    silently hide messages, matching the inbox listing's rule.
    ``kind`` narrows to one notification kind; kinds are open text,
    so an unknown kind matches nothing rather than erroring.

    The result carries the flat ``ids`` in digest order (oldest
    first) for handing straight to :func:`mark_digest_read`, plus
    ``by_customer`` (each with its notifications and per-kind counts)
    and ``by_kind`` (each with the customers it touches). The three
    views are built from the same rows, so their counts always add
    up to ``total_unread``.
    """
    checked_customer = (
        require_code(customer_code, field="customer_code") if customer_code is not None else None
    )
    checked_kind = _checked_kind(kind)
    if checked_customer is not None:
        customer = store.fetch_one("SELECT id FROM customers WHERE code = ?", (checked_customer,))
        if customer is None:
            raise NotFoundError(f"customer {checked_customer!r} does not exist")
    rows = store.fetch_all(
        _UNREAD_SELECT + "AND (? IS NULL OR c.code = ?) AND (? IS NULL OR n.kind = ?) "
        "ORDER BY n.created_at, n.id",
        (checked_customer, checked_customer, checked_kind, checked_kind),
    )
    by_customer = _customer_groups(rows)
    by_kind = _kind_groups(rows)
    return {
        "customer_code": checked_customer,
        "kind": checked_kind,
        "total_unread": len(rows),
        "customer_count": len(by_customer),
        "kind_count": len(by_kind),
        "ids": [int(row["id"]) for row in rows],
        "oldest_at": rows[0]["created_at"] if rows else None,
        "newest_at": rows[-1]["created_at"] if rows else None,
        "by_customer": by_customer,
        "by_kind": by_kind,
    }


def _checked_digest(digest: Mapping[str, Any]) -> None:
    missing = {"total_unread", "by_customer", "by_kind"} - set(digest)
    if missing:
        raise ValidationError(
            f"digest is missing {', '.join(sorted(missing))}; "
            "render the mapping unread_digest returned",
            code="bad_digest",
        )


def render_digest_text(digest: Mapping[str, Any]) -> str:
    """Render a digest as plain text an operator can paste anywhere.

    Customer sections come first, each notification on its own
    indented line with its id and instant, then a by-kind summary.
    The output ends with a newline and is exact for a given digest:
    no wrapping, no truncation, multi-line messages keep their lines
    indented under their entry.
    """
    _checked_digest(digest)
    total = int(digest["total_unread"])
    if total == 0:
        return "Unread notifications: 0\nNo unread notifications.\n"
    by_customer = list(digest["by_customer"])
    by_kind = list(digest["by_kind"])
    lines = [
        f"Unread notifications: {total} across {len(by_customer)} "
        f"customer{'s' if len(by_customer) != 1 else ''} "
        f"({len(by_kind)} kind{'s' if len(by_kind) != 1 else ''})",
        f"Oldest: {digest['oldest_at']}  Newest: {digest['newest_at']}",
    ]
    for group in by_customer:
        lines.append("")
        lines.append(
            f"{group['customer_code']} ({group['customer_name']}): {group['count']} unread"
        )
        for entry in group["kinds"]:
            lines.append(f"  {entry['kind']}: {entry['count']}")
            for row in group["notifications"]:
                if row["kind"] != entry["kind"]:
                    continue
                message_lines = str(row["message"]).splitlines() or [""]
                lines.append(f"    #{row['id']} {row['created_at']} {message_lines[0]}")
                lines.extend(f"      {line}" for line in message_lines[1:])
    lines.append("")
    lines.append("By kind:")
    for entry in by_kind:
        customers = ", ".join(str(code) for code in entry["customer_codes"])
        lines.append(f"  {entry['kind']}: {entry['count']} ({customers})")
    return "\n".join(lines) + "\n"


def _checked_ids(ids: Sequence[int]) -> list[int]:
    if isinstance(ids, (str, bytes)) or not isinstance(ids, Sequence):
        raise ValidationError("ids must be a sequence of notification ids", code="bad_ids")
    if not ids:
        raise ValidationError("ids must name at least one notification", code="bad_ids")
    if len(ids) > MAX_DIGEST_IDS:
        raise ValidationError(
            f"ids names {len(ids)} notifications; at most {MAX_DIGEST_IDS} "
            "can be marked read at once",
            code="too_many_ids",
        )
    checked = [
        require_int(value, field="notification_id", minimum=1, maximum=_MAX_ID) for value in ids
    ]
    seen: set[int] = set()
    duplicates: list[int] = []
    for value in checked:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    if duplicates:
        named = ", ".join(str(value) for value in duplicates)
        raise ValidationError(
            f"ids names notification(s) more than once: {named}",
            code="duplicate_notification",
        )
    return checked


def mark_digest_read(store: Store, actor: str, ids: Sequence[int]) -> dict[str, Any]:
    """Mark exactly ``ids`` read, in one transaction.

    Every id must exist: an unknown id refuses the whole batch with
    nothing marked, naming every missing id. Ids already read keep
    their first read time and are reported under
    ``already_read_ids`` without a new audit row; newly read ids all
    share one ``read_at`` and are audited one by one, matching the
    single-notification mark. Both lists come back in the order the
    caller named them, so the result lines up with the digest the
    ids came from.
    """
    checked_actor = require_actor(actor)
    checked_ids = _checked_ids(ids)
    with store.transaction() as conn:
        rows = store.fetch_all(
            "SELECT id, read_at FROM notifications WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(checked_ids),),
        )
        found = {int(row["id"]): row["read_at"] for row in rows}
        missing = [value for value in checked_ids if value not in found]
        if missing:
            named = ", ".join(str(value) for value in missing)
            raise NotFoundError(f"notification(s) do not exist: {named}")
        marked = [value for value in checked_ids if found[value] is None]
        already = [value for value in checked_ids if found[value] is not None]
        read_at = format_instant(utc_now()) if marked else None
        if marked:
            conn.execute(
                "UPDATE notifications SET read_at = ? "
                "WHERE id IN (SELECT value FROM json_each(?)) AND read_at IS NULL",
                (read_at, json.dumps(marked)),
            )
            for notification_id in marked:
                store.audit(
                    checked_actor,
                    "notification.read",
                    "notification",
                    notification_id,
                    f"read at {read_at} via digest",
                )
        return {
            "requested_ids": checked_ids,
            "marked_read_ids": marked,
            "already_read_ids": already,
            "marked_count": len(marked),
            "already_read_count": len(already),
            "read_at": read_at,
        }
