"""Depots and categories: the places assets live and how they classify.

Split from :mod:`kitward.registry` at the places seam; the shared
registry helpers (the clock, duplicate-code and boolean checks) live
here too, since depot and category registration is where they start.
Codes are unique within their kind and never reused or renamed.
Mutations run inside one write transaction together with their audit
row: either both land or neither does.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ConflictError, ValidationError
from kitward.store import Store
from kitward.store import coded_row as _coded_row
from kitward.store import now_text as now
from kitward.validation import (
    optional_text,
    refuse_nameless_name,
    require_actor,
    require_code,
    require_text,
)


def require_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}", code="bad_bool")
    return value


def check_duplicate(store: Store, sql: str, code: str, kind: str) -> None:
    """Refuse a code already registered, letter case aside.

    ``sql`` selects the stored codes of one kind. The import path
    already treats codes differing only by letter case as the same
    code; registering by hand must not open a second row under the
    other spelling, splitting one identity -- a customer's debt,
    credit limit and block, a vendor's orders, an operator's role,
    a stocked item's price and shelf -- across two rows. Every
    registered kind (customer, asset, depot, category, kit, vendor,
    operator, consumable, spare part) checks through here.
    """
    for row in store.fetch_all(sql):
        stored = str(row["code"])
        if stored.casefold() == code.casefold():
            if stored != code:
                raise ConflictError(
                    f"{kind} code {code!r} already exists as {stored!r}; "
                    "codes that differ only by letter case are the same code",
                    code="duplicate_code",
                )
            raise ConflictError(f"{kind} code {code!r} is already in use", code="duplicate_code")


def depot_row(store: Store, code: str) -> dict[str, Any]:
    return _coded_row(store, "depots", code, field="depot code", noun="depot")


def category_row(store: Store, code: str) -> dict[str, Any]:
    return _coded_row(store, "categories", code, field="category code", noun="category")


def add_depot(store: Store, actor: str, code: str, name: str, address: str = "") -> dict[str, Any]:
    """Register a depot. New depots start active."""
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="depot code")
    refuse_nameless_name(name, field="depot name")
    cleaned_name = require_text(name, field="depot name")
    cleaned_address = optional_text(address, field="depot address")
    with store.transaction() as conn:
        check_duplicate(store, "SELECT code FROM depots", cleaned_code, "depot")
        cursor = conn.execute(
            "INSERT INTO depots(code, name, address, active, created_at) VALUES (?, ?, ?, 1, ?)",
            (cleaned_code, cleaned_name, cleaned_address, now()),
        )
        store.audit(actor, "depot.create", "depot", cursor.lastrowid, cleaned_code)
        return depot_row(store, cleaned_code)


def get_depot(store: Store, code: str) -> dict[str, Any]:
    return depot_row(store, code)


def list_depots(store: Store, include_inactive: bool = False) -> list[dict[str, Any]]:
    """Depots ordered by code; inactive ones only when asked for."""
    if include_inactive:
        return store.fetch_all("SELECT * FROM depots ORDER BY code")
    return store.fetch_all("SELECT * FROM depots WHERE active = 1 ORDER BY code")


def set_depot_active(store: Store, actor: str, code: str, active: bool) -> dict[str, Any]:
    """Activate or deactivate a depot. Setting the current state is a no-op."""
    actor = require_actor(actor)
    wanted = require_bool(active, field="active")
    with store.transaction() as conn:
        depot = depot_row(store, code)
        if bool(depot["active"]) == wanted:
            return depot
        conn.execute("UPDATE depots SET active = ? WHERE id = ?", (1 if wanted else 0, depot["id"]))
        action = "depot.activate" if wanted else "depot.deactivate"
        store.audit(actor, action, "depot", int(depot["id"]), str(depot["code"]))
        return depot_row(store, str(depot["code"]))


# --------------------------------------------------------------------------
# Categories
# --------------------------------------------------------------------------


def add_category(store: Store, actor: str, code: str, name: str) -> dict[str, Any]:
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="category code")
    refuse_nameless_name(name, field="category name")
    cleaned_name = require_text(name, field="category name")
    with store.transaction() as conn:
        check_duplicate(store, "SELECT code FROM categories", cleaned_code, "category")
        cursor = conn.execute(
            "INSERT INTO categories(code, name, created_at) VALUES (?, ?, ?)",
            (cleaned_code, cleaned_name, now()),
        )
        store.audit(actor, "category.create", "category", cursor.lastrowid, cleaned_code)
        return category_row(store, cleaned_code)


def get_category(store: Store, code: str) -> dict[str, Any]:
    return category_row(store, code)


def list_categories(store: Store) -> list[dict[str, Any]]:
    return store.fetch_all("SELECT * FROM categories ORDER BY code")
