"""Customer groups: related accounts rolled up for balance and credit.

A group is a label such as a parent company, a franchise or a buying
co-operative whose member accounts stay separate customers with their
own balances and credit limits. Membership is recorded without a group
table: :func:`assign_group` and :func:`remove_group` each write one
audit row on the customer, and the latest such row is the customer's
current membership. A customer belongs to at most one group at a time;
assigning a new group moves them, and the audit trail keeps the whole
history of moves.

Group figures are exact sums of the member figures. Balances follow
the ledger definition (charges less settlements; deposit custody
excluded), so a group total always reconciles with the customer
balances report. Credit exposure is what the group owes against the
credit it was granted: a member limit of zero means checkout enforces
no limit for that member, so such members contribute exposure but no
limit, and the report says how many there are rather than pretending
the summed limit covers them.

State is a marker convention over the audit log, not a table. The
database file is the security boundary, but through the API only this
module writes these actions and every change re-checks membership
inside its transaction. An unparseable marker (only possible through
direct database writes) leaves that customer groupless and is counted
as ``unreadable_records`` instead of being guessed at.

Limits: a group exists only while it has members, so an emptied group
disappears from :func:`list_groups`; group codes are labels, not
registered records, and carry no name or limit of their own (a group
limit can be passed to :func:`group_credit_exposure` per call);
membership changes do not move money, block anyone or change any
member's own credit limit.
"""

from __future__ import annotations

import json
from typing import Any

from kitward import reports
from kitward.customer_groups_membership import ASSIGNED_ACTION, REMOVED_ACTION
from kitward.customer_groups_membership import group_code as _group_code
from kitward.customer_groups_membership import member_rows as _member_rows
from kitward.customer_groups_membership import memberships as _memberships
from kitward.customers import _customer_row
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.store import Store
from kitward.validation import require_actor

__all__ = [
    "ASSIGNED_ACTION",
    "REMOVED_ACTION",
    "assign_group",
    "customer_group",
    "group_balances",
    "group_credit_exposure",
    "group_members",
    "list_groups",
    "remove_group",
]


def assign_group(store: Store, actor: str, customer_code: str, group_code: str) -> dict[str, Any]:
    """Put a customer in a group, moving them out of any previous one.

    Assigning the group the customer already belongs to is a no-op and
    writes no audit row. Blocked customers may be grouped; grouping is
    reporting, not permission to rent.
    """
    actor = require_actor(actor)
    group = _group_code(group_code)
    with store.transaction():
        customer = _customer_row(store, customer_code)
        memberships, _ = _memberships(store)
        current = memberships.get(int(customer["id"]))
        previous = str(current["group_code"]) if current is not None else None
        if previous == group:
            return {
                "customer_code": str(customer["code"]),
                "group_code": group,
                "previous_group_code": previous,
                "changed": False,
            }
        store.audit(
            actor,
            ASSIGNED_ACTION,
            "customer",
            int(customer["id"]),
            json.dumps({"group": group}, sort_keys=True),
        )
        return {
            "customer_code": str(customer["code"]),
            "group_code": group,
            "previous_group_code": previous,
            "changed": True,
        }


def remove_group(store: Store, actor: str, customer_code: str) -> dict[str, Any]:
    """Take a customer out of their group. Groupless is a no-op."""
    actor = require_actor(actor)
    with store.transaction():
        customer = _customer_row(store, customer_code)
        memberships, _ = _memberships(store)
        current = memberships.get(int(customer["id"]))
        if current is None:
            return {
                "customer_code": str(customer["code"]),
                "group_code": None,
                "previous_group_code": None,
                "changed": False,
            }
        previous = str(current["group_code"])
        store.audit(
            actor,
            REMOVED_ACTION,
            "customer",
            int(customer["id"]),
            json.dumps({"group": previous}, sort_keys=True),
        )
        return {
            "customer_code": str(customer["code"]),
            "group_code": None,
            "previous_group_code": previous,
            "changed": True,
        }


def customer_group(store: Store, customer_code: str) -> dict[str, Any]:
    """One customer's current group, or ``group_code`` None if groupless."""
    customer = _customer_row(store, customer_code)
    memberships, unreadable = _memberships(store)
    current = memberships.get(int(customer["id"]))
    return {
        "customer_code": str(customer["code"]),
        "group_code": str(current["group_code"]) if current is not None else None,
        "assigned_at": current["assigned_at"] if current is not None else None,
        "assigned_by": current["assigned_by"] if current is not None else None,
        "unreadable_records": unreadable,
    }


def list_groups(store: Store) -> list[dict[str, Any]]:
    """Every group that currently has members, ordered by group code."""
    memberships, _ = _memberships(store)
    counts: dict[str, int] = {}
    for membership in memberships.values():
        group = str(membership["group_code"])
        counts[group] = counts.get(group, 0) + 1
    return [{"group_code": group, "member_count": counts[group]} for group in sorted(counts)]


def group_members(store: Store, group_code: str) -> dict[str, Any]:
    """The members of one group. An unknown group simply has none."""
    group = _group_code(group_code)
    members, unreadable = _member_rows(store, group)
    return {
        "group_code": group,
        "member_count": len(members),
        "members": members,
        "unreadable_records": unreadable,
    }


def _balances_by_code(store: Store) -> dict[str, dict[str, Any]]:
    return {str(row["customer_code"]): row for row in reports.customer_balances(store)}


def group_balances(store: Store, group_code: str) -> dict[str, Any]:
    """Member balances and their exact sum for one group.

    ``total_balance_cents`` is the signed sum (credit balances offset
    what others owe); ``total_owed_cents`` sums only positive balances
    and ``total_in_credit_cents`` only the credit side, so neither
    direction is hidden inside the net figure. Deposits held are
    custody money and reported separately, never netted in.
    """
    group = _group_code(group_code)
    members, unreadable = _member_rows(store, group)
    balances = _balances_by_code(store)
    rows = []
    for member in members:
        balance = balances[member["customer_code"]]
        rows.append(
            {
                "customer_code": member["customer_code"],
                "name": member["name"],
                "blocked": member["blocked"],
                "balance_cents": int(balance["balance_cents"]),
                "charges_cents": int(balance["charges_cents"]),
                "payments_cents": int(balance["payments_cents"]),
                "deposit_held_cents": int(balance["deposit_held_cents"]),
                "credit_limit_cents": member["credit_limit_cents"],
            }
        )
    return {
        "group_code": group,
        "member_count": len(rows),
        "members": rows,
        "total_balance_cents": sum(row["balance_cents"] for row in rows),
        "total_owed_cents": sum(max(row["balance_cents"], 0) for row in rows),
        "total_in_credit_cents": sum(min(row["balance_cents"], 0) for row in rows),
        "total_charges_cents": sum(row["charges_cents"] for row in rows),
        "total_payments_cents": sum(row["payments_cents"] for row in rows),
        "total_deposit_held_cents": sum(row["deposit_held_cents"] for row in rows),
        "unreadable_records": unreadable,
    }


def group_credit_exposure(
    store: Store, group_code: str, group_limit_cents: int | None = None
) -> dict[str, Any]:
    """What the group owes against the credit granted to its members.

    Exposure is the sum of positive member balances: one member in
    credit does not cover another member's debt. The summed limit
    counts only members with an enforced limit (above zero, matching
    checkout); members without one are counted in
    ``members_without_limit`` and their exposure is shown separately,
    so ``over_member_limits`` is judged only where a limit exists.
    ``group_limit_cents`` optionally caps the whole group's exposure;
    utilisation is exposure as a percentage of that cap, two decimals
    half-up, or None when no cap was given or the cap is zero.
    """
    group = _group_code(group_code)
    limit: int | None = None
    if group_limit_cents is not None:
        limit = require_storable_cents(
            require_cents(group_limit_cents, field="group_limit_cents", minimum=0),
            field="group_limit_cents",
        )
    balances = group_balances(store, group)
    rows = balances["members"]
    exposure = int(balances["total_owed_cents"])
    limited = [row for row in rows if row["credit_limit_cents"] > 0]
    unlimited = [row for row in rows if row["credit_limit_cents"] == 0]
    member_limit_total = sum(row["credit_limit_cents"] for row in limited)
    limited_exposure = sum(max(row["balance_cents"], 0) for row in limited)
    over_limit_members = [
        row["customer_code"] for row in limited if row["balance_cents"] > row["credit_limit_cents"]
    ]
    utilisation: float | None = None
    if limit is not None and limit > 0:
        # Exact half-up at two decimals; exposure is never negative.
        scaled = (2 * exposure * 10_000 + limit) // (2 * limit)
        utilisation = scaled / 100
    return {
        "group_code": group,
        "member_count": len(rows),
        "exposure_cents": exposure,
        "total_balance_cents": int(balances["total_balance_cents"]),
        "member_credit_limit_cents": member_limit_total,
        "limited_exposure_cents": limited_exposure,
        "members_without_limit": len(unlimited),
        "unlimited_exposure_cents": sum(max(row["balance_cents"], 0) for row in unlimited),
        "over_member_limits": limited_exposure > member_limit_total,
        "members_over_limit": over_limit_members,
        "group_limit_cents": limit,
        "over_group_limit": limit is not None and exposure > limit,
        "headroom_cents": None if limit is None else limit - exposure,
        "utilisation_percent": utilisation,
        "unreadable_records": int(balances["unreadable_records"]),
    }
