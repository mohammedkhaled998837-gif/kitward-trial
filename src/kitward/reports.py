"""Operational reports over the rental ledger.

Every report is a read-only, set-based query: aggregation, clipping and
splitting happen in SQLite, and Python only shapes the aggregated rows.
Money stays in integer cents throughout. Windows are half-open
``[starts_at, ends_at)`` so back-to-back periods never double count, and
instants may be passed either as aware datetimes or as ISO-8601 text with
an explicit offset.

Customer-ledger reports (receivables aging, statements) live in
:mod:`kitward.ledger_reports`; per-asset reports (history, return on
investment) live in :mod:`kitward.asset_reports`.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.deposit_balance import customer_deposit_held
from kitward.ledger_rows import customer_balance_detail
from kitward.reports_money import depot_profit, revenue
from kitward.reports_support import Instant
from kitward.reports_support import instant_text as _instant_text
from kitward.reports_support import window as _window
from kitward.store import Store

__all__ = [
    "Instant",
    "_instant_text",
    "_window",
    "customer_balances",
    "depot_profit",
    "overdue_rentals",
    "revenue",
    "utilization",
]


def utilization(store: Store, starts_at: Instant, ends_at: Instant) -> list[dict[str, Any]]:
    """Booked share of the window for every asset, idle assets included.

    Only ``confirmed`` and ``fulfilled`` reservations count; drafts,
    cancellations and expiries never held the asset. Each booking is
    clipped to the window in SQL, so a reservation straddling either edge
    contributes only the part inside. Overlapping bookings on one asset
    (which the booking rules should prevent) are summed as recorded, so
    the percentage can exceed 100 rather than hiding the clash.
    """
    start_text, end_text, window_seconds = _window(starts_at, ends_at)
    rows = store.fetch_all(
        """
        SELECT a.code AS code,
               a.name AS name,
               d.code AS depot_code,
               COALESCE(SUM(
                   CASE WHEN r.id IS NULL THEN 0
                        ELSE CAST(strftime('%s', MIN(r.ends_at, ?))
                                  - strftime('%s', MAX(r.starts_at, ?)) AS INTEGER)
                   END), 0) AS booked_seconds
        FROM assets a
        JOIN depots d ON d.id = a.depot_id
        LEFT JOIN reservation_lines rl ON rl.asset_id = a.id
        LEFT JOIN reservations r
               ON r.id = rl.reservation_id
              AND r.status IN ('confirmed', 'fulfilled')
              AND r.starts_at < ?
              AND r.ends_at > ?
        GROUP BY a.id, a.code, a.name, d.code
        ORDER BY a.code
        """,
        (end_text, start_text, end_text, start_text),
    )
    report: list[dict[str, Any]] = []
    for row in rows:
        booked = int(row["booked_seconds"])
        report.append(
            {
                "code": row["code"],
                "name": row["name"],
                "depot_code": row["depot_code"],
                "booked_seconds": booked,
                "window_seconds": window_seconds,
                "utilization_percent": float(
                    (Decimal(booked * 100) / Decimal(window_seconds)).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                ),
            }
        )
    return report


def customer_balances(store: Store, only_outstanding: bool = False) -> list[dict[str, Any]]:
    """What each customer has been charged, has settled and still owes.

    Every figure is the one balance detail the customer command,
    credit control, reminders, groups and the doctor read:
    ``balance_cents`` is charges plus the tax each rental carries
    at its stored rate (``tax_cents``, named ``incl. tax`` or
    ``before tax`` by ``tax_status``), less settlements. Payments
    and write-offs settle, ordinary refunds reopen; deposit money
    is custody, reported separately as ``deposit_held_cents`` from
    the one deposit balance, and never changes what is owed. A
    negative balance is credit in the customer's favour. With
    ``only_outstanding`` only customers who owe money (positive
    balance) are returned.
    """
    rows = store.fetch_all("SELECT id, code, name FROM customers ORDER BY code")
    balances = []
    for row in rows:
        detail = customer_balance_detail(store, int(row["id"]))
        balances.append(
            {
                "customer_code": row["code"],
                "name": row["name"],
                "charges_cents": detail["charges_cents"],
                "tax_cents": detail["tax_cents"],
                "tax_status": detail["tax_status"],
                "payments_cents": detail["payments_cents"],
                "balance_cents": detail["balance_cents"],
                "deposit_held_cents": customer_deposit_held(store, int(row["id"])),
            }
        )
    if only_outstanding:
        balances = [row for row in balances if row["balance_cents"] > 0]
    return balances


def overdue_rentals(store: Store, as_of: Instant) -> list[dict[str, Any]]:
    """Rentals still out past their due instant, oldest due date first.

    ``days_overdue`` counts whole 24-hour days past ``due_at``; a rental
    due an hour ago is listed with ``days_overdue`` of 0 rather than hidden
    until a full day has passed.
    """
    _, as_of_text = _instant_text(as_of, field="as_of")
    rows = store.fetch_all(
        """
        SELECT rt.id AS rental_id,
               rt.reservation_id AS reservation_id,
               cu.code AS customer_code,
               cu.name AS customer_name,
               rt.checked_out_at AS checked_out_at,
               rt.due_at AS due_at,
               CAST((strftime('%s', ?) - strftime('%s', rt.due_at)) / 86400
                    AS INTEGER) AS days_overdue,
               rt.deposit_held_cents AS deposit_held_cents,
               a.code AS asset_code
        FROM rentals rt
        JOIN reservations r ON r.id = rt.reservation_id
        JOIN customers cu ON cu.id = r.customer_id
        LEFT JOIN reservation_lines rl ON rl.reservation_id = r.id
        LEFT JOIN assets a ON a.id = rl.asset_id
        WHERE rt.status = 'out' AND rt.due_at < ?
          AND NOT EXISTS (
              SELECT 1 FROM rental_line_returns lr
              WHERE lr.rental_id = rt.id AND lr.asset_id = rl.asset_id
          )
        ORDER BY rt.due_at, rt.id, a.code
        """,
        (as_of_text, as_of_text),
    )
    report: list[dict[str, Any]] = []
    for row in rows:
        if report and report[-1]["rental_id"] == row["rental_id"]:
            if row["asset_code"] is not None:
                report[-1]["asset_codes"].append(row["asset_code"])
            continue
        report.append(
            {
                "rental_id": int(row["rental_id"]),
                "reservation_id": int(row["reservation_id"]),
                "customer_code": row["customer_code"],
                "customer_name": row["customer_name"],
                "checked_out_at": row["checked_out_at"],
                "due_at": row["due_at"],
                "asset_codes": [row["asset_code"]] if row["asset_code"] is not None else [],
                "days_overdue": int(row["days_overdue"]),
                "deposit_held_cents": int(row["deposit_held_cents"]),
            }
        )
    return report
