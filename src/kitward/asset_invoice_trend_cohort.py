"""Cohort loading for the asset invoice trend.

Per-rental invoice figures classified exactly as the ledger, and
per-asset monthly invoice shares in scope with reconciliation beside
them. The report module owns validation, trend reading and assembly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_revenue_trend_cohort import split as _split
from kitward.money import percent_of
from kitward.store import Store
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import reservation_lines as _reservation_lines
from kitward.trend_support import stamp_seen_counts as _stamp_seen_counts

MONEY_KEYS = (
    "subtotal_cents", "adjustments_cents", "tax_cents", "total_cents",
    "payments_applied_cents", "balance_due_cents", "deposit_held_cents",
    "deposit_refunded_cents", "deposit_remaining_cents",
)  # fmt: skip
SUM_KEYS = (*MONEY_KEYS, "invoice_count", "charge_count")


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


def invoice_figures(
    store: Store, start_text: str, end_text: str, tax_percent: int
) -> dict[int, dict[str, int]]:
    """Per-rental invoice figures, classified exactly as the ledger."""
    figures: dict[int, dict[str, int]] = {}
    for row in store.fetch_all(
        """
        SELECT rental_id, amount_cents FROM charges WHERE rental_id IN
            (SELECT id FROM rentals WHERE status = 'returned'
             AND returned_at >= ? AND returned_at < ?)
        """,
        (start_text, end_text),
    ):
        entry = figures.setdefault(int(row["rental_id"]), dict.fromkeys(SUM_KEYS, 0))
        amount = int(row["amount_cents"])
        entry["subtotal_cents"] += amount
        if amount < 0:
            entry["adjustments_cents"] += amount
        entry["charge_count"] += 1
    for row in store.fetch_all(
        """
        SELECT rental_id, kind, amount_cents, note FROM payments
        WHERE rental_id IN (SELECT id FROM rentals WHERE status = 'returned'
             AND returned_at >= ? AND returned_at < ?)
        """,
        (start_text, end_text),
    ):
        entry = figures.setdefault(int(row["rental_id"]), dict.fromkeys(SUM_KEYS, 0))
        kind, amount = str(row["kind"]), int(row["amount_cents"])
        if kind == "refund" and str(row["note"]).lower().startswith("deposit refund"):
            entry["deposit_refunded_cents"] += amount  # custody, never settlement
        elif kind == "refund":
            entry["payments_applied_cents"] -= amount
        elif kind in ("payment", "writeoff"):
            entry["payments_applied_cents"] += amount
        # Deposit payments are custody taken; held comes from the rental.
    for entry in figures.values():
        subtotal = entry["subtotal_cents"]
        entry["tax_cents"] = percent_of(subtotal, tax_percent) if subtotal > 0 else 0
        entry["total_cents"] = subtotal + entry["tax_cents"]
        entry["balance_due_cents"] = entry["total_cents"] - entry["payments_applied_cents"]
    return figures


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    scope_ids: set[int],
    tax_percent: int,
) -> dict[str, Any]:
    """Per-asset monthly invoice shares in scope, plus reconciliation."""
    rentals = store.fetch_all(
        """
        SELECT rt.id, rt.reservation_id, rv.customer_id, rt.deposit_held_cents,
               substr(rt.returned_at, 1, 7) AS month
        FROM rentals rt JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE rt.status = 'returned' AND rt.returned_at >= ? AND rt.returned_at < ?
        ORDER BY rt.id
        """,
        (start_text, end_text),
    )
    figures = invoice_figures(store, start_text, end_text, tax_percent)
    lines_by_reservation = _reservation_lines(
        store,
        "SELECT reservation_id FROM rentals "
        "WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?",
        (start_text, end_text),
    )
    state = _cohort_state(segments, blank_month, SUM_KEYS)

    def add(target: dict[str, Any], values: Mapping[str, int]) -> None:
        for key in SUM_KEYS:
            target[key] += values[key]

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        held = int(rental["deposit_held_cents"])
        whole = dict(figures.get(rental_id, dict.fromkeys(SUM_KEYS, 0)))
        whole["deposit_held_cents"] = held
        whole["deposit_remaining_cents"] = held - whole["deposit_refunded_cents"]
        whole["invoice_count"] = 1
        add(state.window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(state.unattributed[month], whole)
            state.stray_rentals[month].add(rental_id)
            state.stray_customers[month].add(int(rental["customer_id"]))
            continue
        shares: list[dict[str, int]] = []
        for key in SUM_KEYS:
            part, remainder = _split(whole[key], len(lines))
            for index in range(len(lines)):
                if len(shares) == index:
                    shares.append(dict.fromkeys(SUM_KEYS, 0))
                shares[index][key] = part + (remainder if index == 0 else 0)
        # Counts are incidences, not split money: each line saw the
        # whole invoice and all its charges.
        for share in shares:
            share["invoice_count"] = 1
            share["charge_count"] = whole["charge_count"]
            # Derived figures follow their parts per line, so every
            # asset's invoice identity holds to the cent.
            share["total_cents"] = share["subtotal_cents"] + share["tax_cents"]
            share["balance_due_cents"] = share["total_cents"] - share["payments_applied_cents"]
            share["deposit_remaining_cents"] = (
                share["deposit_held_cents"] - share["deposit_refunded_cents"]
            )
        for asset_id, share in zip(lines, shares, strict=True):
            if asset_id not in scope_ids:
                add(state.outside, share)
                continue
            cell = state.cell(asset_id, month, blank_month)
            add(cell, share)
            state.track_seen(
                asset_id, month, rental_id=rental_id, customer_id=int(rental["customer_id"])
            )
    _stamp_seen_counts(
        state.monthly,
        state.unattributed,
        rentals_seen=state.rentals_seen,
        stray_rentals=state.stray_rentals,
        customers_seen=state.customers_seen,
        stray_customers=state.stray_customers,
    )
    still_out = store.fetch_one(
        "SELECT COUNT(*) AS n FROM rentals WHERE status = 'out' AND checked_out_at < ?",
        (end_text,),
    )
    return dict(
        monthly=state.monthly,
        asset_rentals=state.asset_rentals,
        scope_rentals_by_month=state.scope_rentals_by_month,
        unattributed=state.unattributed,
        outside=state.outside,
        window=state.window,
        window_invoice_count=len(rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
