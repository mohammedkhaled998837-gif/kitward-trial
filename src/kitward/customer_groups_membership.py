"""Customer group membership: the audit-marker layer.

Membership is recorded without a group table: assignment and removal
each write one audit row on the customer, and the latest such row is
the customer's current membership. This module owns reading that
state back: the marker actions, the group named by a marker, the
current membership per customer, and the member rows for one group.

An unparseable marker (only possible through direct database writes)
leaves that customer groupless and is counted as unreadable instead
of being guessed at.
"""

from __future__ import annotations

import json
from typing import Any

from kitward.store import Store
from kitward.validation import require_code

# Membership changes are audit rows under these actions; see docstring.
ASSIGNED_ACTION = "customer_group.assigned"
REMOVED_ACTION = "customer_group.removed"
_ACTIONS = (ASSIGNED_ACTION, REMOVED_ACTION)


def group_code(value: str) -> str:
    return require_code(value, field="group code")


def marker_group(detail: str) -> str | None:
    """The group named by an assignment marker, or None if unreadable."""
    try:
        payload = json.loads(detail)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    group = payload.get("group")
    if not isinstance(group, str) or not group.strip():
        return None
    return group


def memberships(store: Store) -> tuple[dict[int, dict[str, Any]], int]:
    """Current membership per customer id, plus the unreadable count.

    One set-based pass: the latest group marker for every customer.
    Customers whose latest marker is a removal, or cannot be read, are
    groupless; unreadable markers are counted, never guessed.
    """
    rows = store.fetch_all(
        "SELECT a.entity_id AS customer_id, a.action, a.detail, a.actor, a.created_at "
        "FROM audit_log a "
        "JOIN (SELECT entity_id, MAX(id) AS latest_id FROM audit_log "
        "WHERE entity = 'customer' AND action IN (?, ?) GROUP BY entity_id) latest "
        "ON latest.latest_id = a.id",
        _ACTIONS,
    )
    current: dict[int, dict[str, Any]] = {}
    unreadable = 0
    for row in rows:
        if row["action"] == REMOVED_ACTION:
            continue
        group = marker_group(str(row["detail"]))
        if group is None:
            unreadable += 1
            continue
        current[int(row["customer_id"])] = {
            "group_code": group,
            "assigned_at": str(row["created_at"]),
            "assigned_by": str(row["actor"]),
        }
    return current, unreadable


def member_rows(store: Store, code: str) -> tuple[list[dict[str, Any]], int]:
    """Member customer rows for one group, ordered by customer code."""
    current, unreadable = memberships(store)
    member_ids = [
        customer_id
        for customer_id, membership in current.items()
        if membership["group_code"] == code
    ]
    if not member_ids:
        return [], unreadable
    # Bound JSON array expanded by json_each, so the SQL text never
    # depends on how many members the group has.
    customers = store.fetch_all(
        "SELECT id, code, name, credit_limit_cents, blocked FROM customers "
        "WHERE id IN (SELECT value FROM json_each(?)) ORDER BY code",
        (json.dumps(member_ids),),
    )
    members = []
    for customer in customers:
        membership = current[int(customer["id"])]
        members.append(
            {
                "customer_id": int(customer["id"]),
                "customer_code": str(customer["code"]),
                "name": str(customer["name"]),
                "blocked": bool(customer["blocked"]),
                "credit_limit_cents": int(customer["credit_limit_cents"]),
                "assigned_at": membership["assigned_at"],
                "assigned_by": membership["assigned_by"],
            }
        )
    return members, unreadable
