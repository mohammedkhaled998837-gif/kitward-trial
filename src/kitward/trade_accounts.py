"""Trade account applications: a company customer asks for credit terms.

An application is submitted for an existing customer, then approved with
a credit limit and payment terms or rejected with a reason. Approval
writes the approved limit onto the customer's existing
``credit_limit_cents`` in the same transaction, so checkout and credit
control keep reading the one limit they already enforce; the terms live
on the application record. A customer may apply again after a decision
(for example for a higher limit), but never has two applications
waiting at once.

Money is integer cents throughout. Timestamps are stored in UTC and
shown beside a local rendering in the caller's timezone (or the shop
timezone when configured). A database that cannot be read is an
environment error, never an empty list.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.customers import _customer_row
from kitward.errors import ConflictError, EnvironmentError_, NotFoundError, ValidationError
from kitward.money import require_cents
from kitward.registry import _now
from kitward.store import Store
from kitward.validation import optional_text, require_actor, require_int, require_text

STATUSES = ("submitted", "approved", "rejected")


def _read(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    try:
        return store.fetch_all(sql, params)
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"trade account applications could not be read: {exc}",
            code="trade_account_read_failed",
        ) from exc


def _zone(store: Store, timezone: str | None) -> tuple[tzinfo, str]:
    if timezone:
        name = require_text(timezone, field="timezone", max_length=64)
        try:
            return ZoneInfo(name), name
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            raise ValidationError(
                f"timezone {name!r} is not a known timezone", code="bad_timezone"
            ) from None
    rows = _read(store, "SELECT timezone FROM shop_settings WHERE id = 1")
    if rows:
        name = str(rows[0]["timezone"]).strip()
        try:
            return ZoneInfo(name), name
        except (ZoneInfoNotFoundError, ValueError, KeyError):
            raise ValidationError(
                f"configured shop timezone {name!r} is not a known timezone",
                code="bad_timezone",
            ) from None
    local = datetime.now().astimezone()
    return local.tzinfo or ZoneInfo("UTC"), local.tzname() or "local"


def _local(value: Any, zone: tzinfo, zone_name: str) -> str | None:
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise EnvironmentError_(
            "trade account application has an unreadable stored time",
            code="trade_account_read_failed",
        ) from None
    if moment.tzinfo is None:
        raise EnvironmentError_(
            "trade account application has an unreadable stored time",
            code="trade_account_read_failed",
        )
    return f"{moment.astimezone(zone).strftime('%Y-%m-%d %H:%M')} {zone_name}"


def _present(row: dict[str, Any], zone: tzinfo, zone_name: str) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "customer_code": str(row["customer_code"]),
        "status": str(row["status"]),
        "requested_limit_cents": int(row["requested_limit_cents"]),
        "approved_limit_cents": (
            None if row["approved_limit_cents"] is None else int(row["approved_limit_cents"])
        ),
        "requested_terms_days": int(row["requested_terms_days"]),
        "approved_terms_days": (
            None if row["approved_terms_days"] is None else int(row["approved_terms_days"])
        ),
        "note": str(row["note"]),
        "decision_reason": str(row["decision_reason"]),
        "applied_at": str(row["applied_at"]),
        "applied_at_local": _local(row["applied_at"], zone, zone_name),
        "decided_at": None if row["decided_at"] is None else str(row["decided_at"]),
        "decided_at_local": _local(row["decided_at"], zone, zone_name),
        "decided_by": str(row["decided_by"]),
        "timezone": zone_name,
    }


_SELECT = (
    "SELECT a.*, c.code AS customer_code FROM trade_account_applications a "
    "JOIN customers c ON c.id = a.customer_id "
)


def _latest(store: Store, customer_id: int) -> dict[str, Any] | None:
    rows = _read(
        store, _SELECT + "WHERE a.customer_id = ? ORDER BY a.id DESC LIMIT 1", (customer_id,)
    )
    return rows[0] if rows else None


def _submitted(store: Store, customer_id: int, code: str) -> dict[str, Any]:
    rows = _read(
        store,
        _SELECT + "WHERE a.customer_id = ? AND a.status = 'submitted' ORDER BY a.id DESC LIMIT 1",
        (customer_id,),
    )
    if not rows:
        raise NotFoundError(
            f"customer {code!r} has no submitted trade account application",
            code="trade_application_not_found",
        )
    return rows[0]


def apply_trade_account(
    store: Store,
    actor: str,
    code: str,
    requested_limit_cents: int,
    requested_terms_days: int,
    note: str = "",
    timezone: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    limit = require_cents(requested_limit_cents, field="requested credit limit", minimum=1)
    terms = require_int(requested_terms_days, field="payment terms days", minimum=1, maximum=365)
    cleaned_note = optional_text(note, field="application note")
    zone, zone_name = _zone(store, timezone)
    with store.transaction() as conn:
        customer = _customer_row(store, code)
        waiting = _read(
            store,
            "SELECT id FROM trade_account_applications "
            "WHERE customer_id = ? AND status = 'submitted'",
            (customer["id"],),
        )
        if waiting:
            raise ConflictError(
                f"customer {customer['code']!r} already has a submitted trade account application",
                code="trade_application_pending",
            )
        cursor = conn.execute(
            "INSERT INTO trade_account_applications(customer_id, status, "
            "requested_limit_cents, requested_terms_days, note, applied_at) "
            "VALUES (?, 'submitted', ?, ?, ?, ?)",
            (customer["id"], limit, terms, cleaned_note, _now()),
        )
        store.audit(
            actor, "customer.trade_apply", "customer", int(customer["id"]), str(customer["code"])
        )
        row = _read(store, _SELECT + "WHERE a.id = ?", (cursor.lastrowid,))[0]
        return _present(row, zone, zone_name)


def approve_trade_account(
    store: Store,
    actor: str,
    code: str,
    approved_limit_cents: int,
    approved_terms_days: int,
    timezone: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    limit = require_cents(approved_limit_cents, field="approved credit limit", minimum=1)
    terms = require_int(approved_terms_days, field="payment terms days", minimum=1, maximum=365)
    zone, zone_name = _zone(store, timezone)
    with store.transaction() as conn:
        customer = _customer_row(store, code)
        application = _submitted(store, int(customer["id"]), str(customer["code"]))
        conn.execute(
            "UPDATE trade_account_applications SET status = 'approved', "
            "approved_limit_cents = ?, approved_terms_days = ?, decided_at = ?, "
            "decided_by = ? WHERE id = ?",
            (limit, terms, _now(), actor, application["id"]),
        )
        # The one limit checkout already enforces; no second copy to drift.
        conn.execute(
            "UPDATE customers SET credit_limit_cents = ? WHERE id = ?",
            (limit, customer["id"]),
        )
        store.audit(
            actor, "customer.trade_approve", "customer", int(customer["id"]), str(customer["code"])
        )
        row = _read(store, _SELECT + "WHERE a.id = ?", (application["id"],))[0]
        return _present(row, zone, zone_name)


def reject_trade_account(
    store: Store,
    actor: str,
    code: str,
    reason: str,
    timezone: str | None = None,
) -> dict[str, Any]:
    actor = require_actor(actor)
    cleaned_reason = require_text(reason, field="rejection reason")
    zone, zone_name = _zone(store, timezone)
    with store.transaction() as conn:
        customer = _customer_row(store, code)
        application = _submitted(store, int(customer["id"]), str(customer["code"]))
        conn.execute(
            "UPDATE trade_account_applications SET status = 'rejected', "
            "decision_reason = ?, decided_at = ?, decided_by = ? WHERE id = ?",
            (cleaned_reason, _now(), actor, application["id"]),
        )
        store.audit(
            actor, "customer.trade_reject", "customer", int(customer["id"]), str(customer["code"])
        )
        row = _read(store, _SELECT + "WHERE a.id = ?", (application["id"],))[0]
        return _present(row, zone, zone_name)


def show_trade_account(store: Store, code: str, timezone: str | None = None) -> dict[str, Any]:
    zone, zone_name = _zone(store, timezone)
    customer = _customer_row(store, code)
    row = _latest(store, int(customer["id"]))
    if row is None:
        raise NotFoundError(
            f"customer {customer['code']!r} has no trade account application",
            code="trade_application_not_found",
        )
    return _present(row, zone, zone_name)


def list_trade_accounts(
    store: Store, status: str | None = None, timezone: str | None = None
) -> list[dict[str, Any]]:
    zone, zone_name = _zone(store, timezone)
    if status is None:
        rows = _read(store, _SELECT + "ORDER BY a.id DESC")
    else:
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}", code="bad_choice")
        rows = _read(store, _SELECT + "WHERE a.status = ? ORDER BY a.id DESC", (status,))
    return [_present(row, zone, zone_name) for row in rows]
