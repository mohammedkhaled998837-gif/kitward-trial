"""Working capital trend cohort loading.

The closing snapshot for a month-end and the recorded flows that
explain its movement, read from the registers exactly as the
headline report judges them. Deposit money is custody, never
settlement, so deposit payments are skipped here and deposit
refunds are told apart from ordinary refunds by their ledger
marker.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import working_capital
from kitward.store import Store
from kitward.timeparse import format_instant

DEPOSIT_REFUND_MARKER = "deposit refund"


def snapshot(store: Store, instant: datetime) -> dict[str, Any]:
    report = working_capital.working_capital_report(
        store, as_of=instant, trailing_days=365, months=1, limit=1
    )
    totals: dict[str, Any] = report["totals"]
    return totals


def flows(store: Store, opening: datetime, closing: datetime) -> dict[str, int]:
    """Recorded flows in ``(opening, closing]``, exact cents."""
    bounds = (format_instant(opening), format_instant(closing))
    charge_row = store.fetch_one(
        """
        SELECT COALESCE(SUM(CASE WHEN amount_cents > 0
                                 THEN amount_cents ELSE 0 END), 0) AS gross,
               COALESCE(SUM(CASE WHEN amount_cents < 0
                                 THEN -amount_cents ELSE 0 END), 0) AS credits,
               COUNT(*) AS charge_count
        FROM charges WHERE created_at > ? AND created_at <= ?
        """,
        bounds,
    )
    gross = int(charge_row["gross"]) if charge_row is not None else 0
    credits = int(charge_row["credits"]) if charge_row is not None else 0
    recorded = {
        "billed_gross_cents": gross,
        "billed_credits_cents": credits,
        "billed_net_cents": gross - credits,
        "charge_count": int(charge_row["charge_count"]) if charge_row else 0,
        "cash_payments_cents": 0,
        "writeoffs_cents": 0,
        "ordinary_refunds_cents": 0,
        "deposit_refunds_cents": 0,
        "payment_count": 0,
    }
    for row in store.fetch_all(
        "SELECT kind, amount_cents, note FROM payments WHERE created_at > ? AND created_at <= ?",
        bounds,
    ):
        kind = str(row["kind"])
        amount = int(row["amount_cents"])
        if kind == "deposit":
            continue
        recorded["payment_count"] += 1
        if kind == "refund" and str(row["note"]).lower().startswith(DEPOSIT_REFUND_MARKER):
            recorded["deposit_refunds_cents"] += amount
        elif kind == "refund":
            recorded["ordinary_refunds_cents"] += amount
        elif kind == "writeoff":
            recorded["writeoffs_cents"] += amount
        else:
            recorded["cash_payments_cents"] += amount
    deposit_row = store.fetch_one(
        "SELECT COALESCE(SUM(deposit_held_cents), 0) AS taken, COUNT(*) AS rentals "
        "FROM rentals WHERE deposit_held_cents > 0 "
        "AND checked_out_at > ? AND checked_out_at <= ?",
        bounds,
    )
    recorded["deposits_taken_cents"] = int(deposit_row["taken"]) if deposit_row else 0
    recorded["deposit_rental_count"] = int(deposit_row["rentals"]) if deposit_row else 0
    recorded["settlements_cents"] = (
        recorded["cash_payments_cents"]
        + recorded["writeoffs_cents"]
        - recorded["ordinary_refunds_cents"]
    )
    recorded["net_custody_change_cents"] = (
        recorded["deposits_taken_cents"] - recorded["deposit_refunds_cents"]
    )
    return recorded
