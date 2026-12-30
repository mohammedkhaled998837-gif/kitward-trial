"""Vendors: the suppliers purchase orders are placed against.

A vendor is registered active with an optional contact email and lead
time; the lead time supplies a purchase order's expected date when the
order does not carry one. Deactivating a vendor stops new orders to it,
but orders already placed can still be received.
"""

from __future__ import annotations

from typing import Any

from kitward.errors import ConflictError, NotFoundError, ValidationError
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant
from kitward.validation import checked_optional_text as _checked_optional_text
from kitward.validation import (
    require_actor,
    require_code,
    require_text,
)


def _now() -> str:
    return format_instant(utc_now())


def _vendor_row(store: Store, code: str) -> dict[str, Any]:
    cleaned = require_code(code, field="vendor code")
    row = store.fetch_one("SELECT * FROM vendors WHERE code = ?", (cleaned,))
    if row is None:
        raise NotFoundError(f"no vendor with code {cleaned!r}", code="vendor_not_found")
    return row


def create_vendor(
    store: Store,
    actor: str,
    code: str,
    name: str,
    contact_email: str = "",
    lead_time_days: int = 0,
) -> dict[str, Any]:
    """Register an active vendor; lead time supplies expected dates."""
    actor = require_actor(actor)
    cleaned_code = require_code(code, field="vendor code")
    cleaned_name = require_text(name, field="vendor name")
    email = _checked_optional_text(contact_email, field="contact_email", max_length=200)
    local, separator, domain = email.partition("@")
    if email and (
        not separator
        or not local
        or not domain
        or "@" in domain
        # Empty labels (leading, trailing or doubled dots) are not a
        # deliverable address on either side of the sign.
        or local.startswith(".")
        or local.endswith(".")
        or ".." in local
        or domain.startswith(".")
        or domain.endswith(".")
        or ".." in domain
        or any(
            character.isspace() or ord(character) < 32 or ord(character) == 127
            for character in email
        )
    ):
        raise ValidationError(
            f"contact_email must be an email address, got {contact_email!r}", code="bad_email"
        )
    # Checked by hand, not require_int: its message embeds the value, and
    # formatting an integer with thousands of digits raises ValueError.
    if (
        isinstance(lead_time_days, bool)
        or not isinstance(lead_time_days, int)
        or not 0 <= lead_time_days <= 3650
    ):
        raise ValidationError(
            "lead_time_days must be a whole number between 0 and 3650", code="bad_int"
        )
    lead = lead_time_days
    with store.transaction() as conn:
        if store.fetch_one("SELECT id FROM vendors WHERE code = ?", (cleaned_code,)):
            raise ConflictError(
                f"vendor code {cleaned_code!r} is already in use", code="duplicate_code"
            )
        cursor = conn.execute(
            "INSERT INTO vendors(code, name, contact_email, lead_time_days, active, created_at) "
            "VALUES (?, ?, ?, ?, 1, ?)",
            (cleaned_code, cleaned_name, email, lead, _now()),
        )
        store.audit(actor, "vendor.create", "vendor", cursor.lastrowid, cleaned_code)
        return _vendor_row(store, cleaned_code)


def get_vendor(store: Store, code: str) -> dict[str, Any]:
    return _vendor_row(store, code)


def list_vendors(store: Store, include_inactive: bool = False) -> list[dict[str, Any]]:
    """Vendors ordered by code; inactive ones only when asked for."""
    if include_inactive:
        return store.fetch_all("SELECT * FROM vendors ORDER BY code")
    return store.fetch_all("SELECT * FROM vendors WHERE active = 1 ORDER BY code")


def deactivate_vendor(store: Store, actor: str, code: str) -> dict[str, Any]:
    """Stop new orders to a vendor; placed orders can still be received.

    Deactivating an already inactive vendor is a no-op.
    """
    actor = require_actor(actor)
    with store.transaction() as conn:
        vendor = _vendor_row(store, code)
        if not vendor["active"]:
            return vendor
        conn.execute("UPDATE vendors SET active = 0 WHERE id = ?", (vendor["id"],))
        store.audit(actor, "vendor.deactivate", "vendor", int(vendor["id"]), str(vendor["code"]))
        return _vendor_row(store, str(vendor["code"]))
