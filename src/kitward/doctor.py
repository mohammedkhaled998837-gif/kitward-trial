"""Operational doctor: one read-only sweep for things needing attention.

Where :func:`kitward.observability.health` answers "can this database be
trusted, and what is in it?", the doctor answers "what should an operator
act on next?". Each check is a set-based query over current state; nothing
here writes, promotes, expires or otherwise mutates, so running it is
always safe and running it twice gives the same answer for the same
``now``.

Severity is deliberately coarse. Only database integrity and foreign-key
violations are ``critical``: every other figure in the system is suspect
until those are repaired. Operational findings -- overdue kit, money over
a credit limit, a blocked customer holding a future booking -- are
``warning``. A check with no findings is ``ok``. The overall status is
the worst check: ``critical`` if any check is critical, ``warnings`` if
any check warns, otherwise ``ok``.

Definitions follow the modules that own each rule, so the doctor never
disagrees with the feature it points at:

- Maintenance due is :func:`kitward.maintenance.maintenance_due`.
- Overdue rentals are still out past ``due_at``, as in
  :func:`kitward.reports.overdue_rentals`.
- Balances are charges minus settlements with deposit money excluded,
  as in :func:`kitward.reports.customer_balances`. A credit limit of
  zero means no limit is enforced (matching checkout), so only a
  positive limit can be exceeded.
- A waitlist entry is promotable exactly when a promotion sweep would
  offer it now: waiting, window starting at or after ``now``, customer
  not blocked, and the asset free for the whole window (available, with
  no overlapping confirmed/fulfilled reservation, scheduled/in-progress
  maintenance or planned/in-transit transfer). Drafts do not block.
- Deposit money still held on a returned rental is what the ledger
  still shows as refundable: deposit recorded at checkout, less
  refunds and less any part kept against the balance.

Windows are half-open, so a booking ending exactly at ``now`` is over,
and one starting exactly at ``now`` is still ahead. Every check reports
an exact ``count`` and up to five ``sample_ids`` (the earliest or lowest
ids first) so an operator can start with concrete records without the
report growing with the fleet.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import ledger, maintenance, reports
from kitward.errors import ValidationError
from kitward.selection import (
    BLOCKING_MAINTENANCE_STATUSES,
    BLOCKING_RESERVATION_STATUSES,
    BLOCKING_TRANSFER_STATUSES,
)
from kitward.store import Store, utc_now
from kitward.timeparse import format_instant

_SAMPLE_LIMIT = 5

# Worst-last ranking, used to fold check statuses into the overall one.
_SEVERITY = {"ok": 0, "warning": 1, "critical": 2}


def _check(
    name: str,
    severity: str,
    detail: str,
    ids: list[int],
) -> dict[str, Any]:
    """One check result; ``severity`` applies only when there are findings."""
    return {
        "name": name,
        "status": severity if ids else "ok",
        "detail": detail,
        "count": len(ids),
        "sample_ids": ids[:_SAMPLE_LIMIT],
    }


def _ids(store: Store, sql: str, params: tuple[Any, ...] = ()) -> list[int]:
    return [int(row["id"]) for row in store.fetch_all(sql, params)]


def _integrity_check(store: Store) -> dict[str, Any]:
    integrity = store.integrity_check()
    violations = store.fetch_all("PRAGMA foreign_key_check")
    # Each foreign-key row names the offending table and rowid; those
    # rowids are the sample an operator needs to find the damage.
    sample = [int(row["rowid"]) for row in violations if row["rowid"] is not None]
    problems = len(violations) + (0 if integrity == "ok" else 1)
    if problems == 0:
        detail = "integrity check ok, no foreign key violations"
    else:
        tables = sorted({str(row["table"]) for row in violations})
        detail = (
            f"integrity check reported {integrity!r}; "
            f"{len(violations)} foreign key violation(s)"
            + (f" in {', '.join(tables)}" if tables else "")
        )
    return {
        "name": "database_integrity",
        "status": "critical" if problems else "ok",
        "detail": detail,
        "count": problems,
        "sample_ids": sample[:_SAMPLE_LIMIT],
    }


def _overdue_rentals(store: Store, moment: datetime) -> dict[str, Any]:
    overdue = reports.overdue_rentals(store, moment)
    ids = [int(row["rental_id"]) for row in overdue]
    detail = (
        f"{len(ids)} rental(s) still out past their due time" if ids else "no rentals are overdue"
    )
    return _check("overdue_rentals", "warning", detail, ids)


def _maintenance_due(store: Store) -> dict[str, Any]:
    due = maintenance.maintenance_due(store)
    ids = [int(row["asset_id"]) for row in due]
    detail = (
        f"{len(ids)} asset(s) have run a full service interval since last service"
        if ids
        else "no assets are due for service"
    )
    return _check("maintenance_due", "warning", detail, ids)


def _balances_over_credit_limit(store: Store) -> dict[str, Any]:
    customers = {
        str(row["code"]): row
        for row in store.fetch_all("SELECT id, code, credit_limit_cents FROM customers")
    }
    ids: list[int] = []
    for balance in reports.customer_balances(store):
        customer = customers[str(balance["customer_code"])]
        limit = int(customer["credit_limit_cents"])
        # Zero means checkout enforces no limit, so it cannot be exceeded.
        if limit > 0 and int(balance["balance_cents"]) > limit:
            ids.append(int(customer["id"]))
    ids.sort()
    detail = (
        f"{len(ids)} customer(s) owe more than their credit limit"
        if ids
        else "no customer balance exceeds its credit limit"
    )
    return _check("balances_over_credit_limit", "warning", detail, ids)


def _blocked_customers_booked(store: Store, now_text: str) -> dict[str, Any]:
    ids = _ids(
        store,
        "SELECT r.id AS id FROM reservations r "
        "JOIN customers c ON c.id = r.customer_id "
        "WHERE c.blocked = 1 AND r.status = 'confirmed' AND r.ends_at > ? "
        "ORDER BY r.starts_at, r.id",
        (now_text,),
    )
    detail = (
        f"{len(ids)} confirmed reservation(s) not yet ended belong to blocked customers"
        if ids
        else "no blocked customer holds a confirmed reservation"
    )
    return _check("blocked_customers_booked", "warning", detail, ids)


def _waitlist_promotable(store: Store, now_text: str) -> dict[str, Any]:
    # Mirrors the promotion sweep's eligibility in kitward.waitlist,
    # as one set-based query: waiting, window not yet started, customer
    # not blocked, asset available and free for the whole window.
    ids = _ids(
        store,
        "SELECT w.id AS id FROM waitlist_entries w "
        "JOIN customers c ON c.id = w.customer_id AND c.blocked = 0 "
        "JOIN assets a ON a.id = w.asset_id AND a.status = 'available' "
        "WHERE w.status = 'waiting' AND w.starts_at >= ? "
        "AND NOT EXISTS ("
        "  SELECT 1 FROM reservation_lines rl "
        "  JOIN reservations r ON r.id = rl.reservation_id "
        "  WHERE rl.asset_id = w.asset_id "
        "  AND r.status IN (?, ?) "
        "  AND r.starts_at < w.ends_at AND w.starts_at < r.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM maintenance_orders m "
        "  WHERE m.asset_id = w.asset_id "
        "  AND m.status IN (?, ?) "
        "  AND m.starts_at < w.ends_at AND w.starts_at < m.ends_at"
        ") AND NOT EXISTS ("
        "  SELECT 1 FROM transfers t "
        "  WHERE t.asset_id = w.asset_id "
        "  AND t.status IN (?, ?) "
        "  AND t.starts_at < w.ends_at AND w.starts_at < t.ends_at"
        ") ORDER BY w.created_at, w.id",
        (
            now_text,
            *BLOCKING_RESERVATION_STATUSES,
            *BLOCKING_MAINTENANCE_STATUSES,
            *BLOCKING_TRANSFER_STATUSES,
        ),
    )
    detail = (
        f"{len(ids)} waiting entr(ies) could be promoted now"
        if ids
        else "no waitlist entry is promotable now"
    )
    return _check("waitlist_promotable", "warning", detail, ids)


def _maintenance_assets_booked(store: Store, now_text: str) -> dict[str, Any]:
    rows = store.fetch_all(
        "SELECT a.id AS id, COUNT(DISTINCT r.id) AS bookings FROM assets a "
        "JOIN reservation_lines rl ON rl.asset_id = a.id "
        "JOIN reservations r ON r.id = rl.reservation_id "
        "WHERE a.status = 'maintenance' AND r.status = 'confirmed' "
        "AND r.ends_at > ? "
        "GROUP BY a.id ORDER BY a.id",
        (now_text,),
    )
    ids = [int(row["id"]) for row in rows]
    bookings = sum(int(row["bookings"]) for row in rows)
    detail = (
        f"{len(ids)} asset(s) in maintenance hold {bookings} confirmed reservation(s) not yet ended"
        if ids
        else "no asset in maintenance holds a confirmed reservation"
    )
    return _check("maintenance_assets_booked", "warning", detail, ids)


def _deposits_held_after_return(store: Store) -> dict[str, Any]:
    rows = store.fetch_all(
        "SELECT id FROM rentals WHERE status = 'returned' "
        "AND deposit_held_cents > 0 ORDER BY returned_at, id"
    )
    ids = [
        int(row["id"])
        for row in rows
        if int(ledger.rental_statement(store, int(row["id"]))["deposit_remaining_cents"]) > 0
    ]
    detail = (
        f"{len(ids)} returned rental(s) still hold unrefunded deposit money"
        if ids
        else "every returned rental's deposit has been refunded"
    )
    return _check("deposits_held_after_return", "warning", detail, ids)


def _stale_deliveries(store: Store, now_text: str) -> dict[str, Any]:
    ids = _ids(
        store,
        "SELECT id FROM deliveries "
        "WHERE status IN ('scheduled', 'en_route') AND scheduled_at < ? "
        "ORDER BY scheduled_at, id",
        (now_text,),
    )
    detail = (
        f"{len(ids)} delivery/collection job(s) are past their scheduled time and still open"
        if ids
        else "no open delivery job is past its scheduled time"
    )
    return _check("stale_deliveries", "warning", detail, ids)


def doctor(store: Store, now: datetime | None = None) -> dict[str, Any]:
    """Run every operational check against ``now`` (default: current time).

    Read-only: no row is written and no sweep is run, so a promotable
    waitlist entry is reported, not promoted. ``now`` must be aware;
    a naive instant is refused rather than guessed, matching the rest
    of Kitward. Returns ``checked_at``, the overall ``status``
    (``ok``, ``warnings`` or ``critical``) and the ``checks`` list,
    each with ``name``, ``status``, ``detail``, exact ``count`` and up
    to five ``sample_ids``.
    """
    moment = utc_now() if now is None else now
    if not isinstance(moment, datetime) or moment.tzinfo is None:
        raise ValidationError(
            "now needs an explicit offset, for example 2026-01-05T09:00:00Z",
            code="bad_time",
        )
    now_text = format_instant(moment)
    checks = [
        _integrity_check(store),
        _overdue_rentals(store, moment),
        _maintenance_due(store),
        _balances_over_credit_limit(store),
        _blocked_customers_booked(store, now_text),
        _waitlist_promotable(store, now_text),
        _maintenance_assets_booked(store, now_text),
        _deposits_held_after_return(store),
        _stale_deliveries(store, now_text),
    ]
    worst = max(_SEVERITY[str(check["status"])] for check in checks)
    status = {0: "ok", 1: "warnings", 2: "critical"}[worst]
    return {"checked_at": now_text, "status": status, "checks": checks}
