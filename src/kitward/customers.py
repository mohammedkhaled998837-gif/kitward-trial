"""Customers: the accounts that rent the fleet.

A customer is addressed by a short human code that is unique and never
reused or renamed, so a code quoted on an old invoice always resolves to
the same account. New customers start unblocked; blocking stops new
bookings and checkouts without touching history. A credit limit of zero
means no credit: deposits and charges must be covered before kit leaves
the depot.

Mutations run inside one write transaction together with their audit row:
either both land or neither does. Reads return plain dicts.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import NotFoundError
from kitward.money import require_cents
from kitward.registry import _check_duplicate, _now, _require_bool
from kitward.store import Store
from kitward.validation import (
    optional_text,
    refuse_nameless_name,
    require_actor,
    require_code,
    require_text,
)


def _customer_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="customer code")
    row = store.fetch_one("SELECT * FROM customers WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no customer with code {cleaned!r}", code="customer_not_found")
    return row


def add_customer(
    store: Store,
    actor: str,
    code: str,
    name: str,
    contact: str = "",
    credit_limit_cents: int = 0,
) -> dict[str, Any]:
    """Register a customer. New customers start unblocked.

    A credit limit of zero means no credit: deposits and charges must be
    covered before kit leaves the depot.
    """
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="customer code")
    refuse_nameless_name(name, field="customer name")
    cleaned_name = require_text(name, field="customer name")
    cleaned_contact = optional_text(contact, field="customer contact")
    limit = require_cents(credit_limit_cents, field="credit limit", minimum=0)
    with store.transaction() as conn:
        _check_duplicate(store, "SELECT id FROM customers WHERE code = ?", cleaned_code, "customer")
        cursor = conn.execute(
            "INSERT INTO customers(code, name, contact, credit_limit_cents, blocked, "
            "created_at) VALUES (?, ?, ?, ?, 0, ?)",
            (cleaned_code, cleaned_name, cleaned_contact, limit, _now()),
        )
        store.audit(actor, "customer.create", "customer", cursor.lastrowid, cleaned_code)
        return _customer_row(store, cleaned_code)


def get_customer(store: Store, code: str) -> dict[str, Any]:
    return _customer_row(store, code)


def update_customer(
    store: Store,
    actor: str,
    code: str,
    name: str,
    contact: str = "",
    credit_limit_cents: int = 0,
) -> dict[str, Any]:
    """Edit a customer's name, contact and credit limit.

    The code never changes: it is quoted on old invoices and bookings.
    Blocking is separate (:func:`set_customer_blocked`), so an edit can
    never silently unblock an account. Saving the current values is a
    no-op, with no audit row.
    """
    actor = require_actor(actor)
    refuse_nameless_name(name, field="customer name")
    cleaned_name = require_text(name, field="customer name")
    cleaned_contact = optional_text(contact, field="customer contact")
    limit = require_cents(credit_limit_cents, field="credit limit", minimum=0)
    with store.transaction() as conn:
        customer = _customer_row(store, code)
        if (
            str(customer["name"]) == cleaned_name
            and str(customer["contact"]) == cleaned_contact
            and int(customer["credit_limit_cents"]) == limit
        ):
            return customer
        conn.execute(
            "UPDATE customers SET name = ?, contact = ?, credit_limit_cents = ? WHERE id = ?",
            (cleaned_name, cleaned_contact, limit, customer["id"]),
        )
        store.audit(
            actor, "customer.update", "customer", int(customer["id"]), str(customer["code"])
        )
        return _customer_row(store, str(customer["code"]))


def list_customers(store: Store, include_blocked: bool = True) -> list[dict[str, Any]]:
    """Customers ordered by code, blocked ones included unless excluded."""
    if include_blocked:
        return store.fetch_all("SELECT * FROM customers ORDER BY code")
    return store.fetch_all("SELECT * FROM customers WHERE blocked = 0 ORDER BY code")


def set_customer_blocked(store: Store, actor: str, code: str, blocked: bool) -> dict[str, Any]:
    """Block or unblock a customer. Setting the current state is a no-op."""
    actor = require_actor(actor)
    wanted = _require_bool(blocked, field="blocked")
    with store.transaction() as conn:
        customer = _customer_row(store, code)
        if bool(customer["blocked"]) == wanted:
            return customer
        conn.execute(
            "UPDATE customers SET blocked = ? WHERE id = ?",
            (1 if wanted else 0, customer["id"]),
        )
        action = "customer.block" if wanted else "customer.unblock"
        store.audit(actor, action, "customer", int(customer["id"]), str(customer["code"]))
        return _customer_row(store, str(customer["code"]))
