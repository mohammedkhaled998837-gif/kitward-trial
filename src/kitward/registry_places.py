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

from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import (
    optional_text,
    refuse_nameless_name,
    require_actor,
    require_code,
    require_text,
)


def now() -> str:
    return format_instant(utc_now())


def require_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{field} must be true or false, got {value!r}", code="bad_bool")
    return value


def check_duplicate(store: Store, sql: str, code: str, kind: str) -> None:
    if store.fetch_one(sql, (code,)) is not None:
        raise ConflictError(f"{kind} code {code!r} is already in use", code="duplicate_code")


def depot_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="depot code")
    row = store.fetch_one("SELECT * FROM depots WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no depot with code {cleaned!r}", code="depot_not_found")
    return row


def category_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="category code")
    row = store.fetch_one("SELECT * FROM categories WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no category with code {cleaned!r}", code="category_not_found")
    return row


# --------------------------------------------------------------------------
# Depots
# --------------------------------------------------------------------------


def add_depot(store: Store, actor: str, code: str, name: str, address: str = "") -> dict[str, Any]:
    """Register a depot. New depots start active."""
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="depot code")
    refuse_nameless_name(name, field="depot name")
    cleaned_name = require_text(name, field="depot name")
    cleaned_address = optional_text(address, field="depot address")
    with store.transaction() as conn:
        check_duplicate(store, "SELECT id FROM depots WHERE code = ?", cleaned_code, "depot")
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
        check_duplicate(store, "SELECT id FROM categories WHERE code = ?", cleaned_code, "category")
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
