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
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import blank_month_fn as _blank_month_fn
from kitward.trend_support import cohort_state as _cohort_state
from kitward.trend_support import reservation_lines as _reservation_lines
from kitward.trend_support import stamp_seen_counts as _stamp_seen_counts

MONEY_KEYS = (
    "subtotal_cents",
    "adjustments_cents",
    "tax_cents",
    "total_cents",
    "payments_applied_cents",
    "balance_due_cents",
    "deposit_held_cents",
    "deposit_refunded_cents",
    "deposit_remaining_cents",
)
SUM_KEYS = (*MONEY_KEYS, "invoice_count", "charge_count")


blank_month = _blank_month_fn(SUM_KEYS, ("rental_count", "customer_count"))


INVOICE_RESERVATIONS_SQL = """
    SELECT reservation_id FROM rentals
    WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?
    UNION
    SELECT rt.reservation_id FROM charges ch
    JOIN rentals rt ON rt.id = ch.rental_id
    WHERE rt.status = 'returned' AND ch.created_at >= ? AND ch.created_at < ?
    UNION
    SELECT rt.reservation_id FROM payments p
    JOIN rentals rt ON rt.id = p.rental_id
    WHERE rt.status = 'returned' AND p.created_at >= ? AND p.created_at < ?
    """


def invoice_entries(
    store: Store, start_text: str, end_text: str, tax_percent: int
) -> list[dict[str, Any]]:
    """Invoice movements by the month each one belongs to.

    A movement recorded before the return belongs to the return month,
    when the invoice was issued; a movement recorded after the return
    (a cancellation, recreation, discount or late payment) belongs to
    its own month, so a closed month's reported invoice total never
    changes afterwards. The invoice count and deposit held ride in
    the return month only.
    """
    figures: dict[tuple[int, str], dict[str, int]] = {}

    def entry(rental_id: int, month: str) -> dict[str, int]:
        return figures.setdefault((rental_id, month), dict.fromkeys(SUM_KEYS, 0))

    for row in store.fetch_all(
        """
        SELECT ch.rental_id AS rental_id, ch.amount_cents AS amount_cents,
               substr(CASE WHEN ch.created_at < rt.returned_at
                           THEN rt.returned_at ELSE ch.created_at END,
                      1, 7) AS month
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        WHERE rt.status = 'returned'
          AND CASE WHEN ch.created_at < rt.returned_at
                   THEN rt.returned_at ELSE ch.created_at END >= ?
          AND CASE WHEN ch.created_at < rt.returned_at
                   THEN rt.returned_at ELSE ch.created_at END < ?
        """,
        (start_text, end_text),
    ):
        figures_entry = entry(int(row["rental_id"]), str(row["month"]))
        amount = int(row["amount_cents"])
        figures_entry["subtotal_cents"] += amount
        if amount < 0:
            figures_entry["adjustments_cents"] += amount
        figures_entry["charge_count"] += 1
    for row in store.fetch_all(
        """
        SELECT p.rental_id AS rental_id, p.kind AS kind,
               p.amount_cents AS amount_cents, p.note AS note,
               substr(CASE WHEN p.created_at < rt.returned_at
                           THEN rt.returned_at ELSE p.created_at END,
                      1, 7) AS month
        FROM payments p JOIN rentals rt ON rt.id = p.rental_id
        WHERE rt.status = 'returned'
          AND CASE WHEN p.created_at < rt.returned_at
                   THEN rt.returned_at ELSE p.created_at END >= ?
          AND CASE WHEN p.created_at < rt.returned_at
                   THEN rt.returned_at ELSE p.created_at END < ?
        """,
        (start_text, end_text),
    ):
        figures_entry = entry(int(row["rental_id"]), str(row["month"]))
        kind, amount = str(row["kind"]), int(row["amount_cents"])
        if kind == "refund" and str(row["note"]).lower().startswith("deposit refund"):
            figures_entry["deposit_refunded_cents"] += amount  # custody, never settlement
        elif kind == "refund":
            figures_entry["payments_applied_cents"] -= amount
        elif kind in ("payment", "writeoff"):
            figures_entry["payments_applied_cents"] += amount
        # Deposit payments are custody taken; held comes from the rental.
    # Tax is cumulative per invoice, floored at zero: a correction
    # month carries the tax credit on what it removed, a credit-only
    # invoice is owed none, and months sum to tax on the corrected
    # invoice. Charges before the window set the opening cumulative.
    prior: dict[int, int] = {}
    for row in store.fetch_all(
        """
        SELECT ch.rental_id AS rental_id, ch.amount_cents AS amount_cents
        FROM charges ch JOIN rentals rt ON rt.id = ch.rental_id
        WHERE rt.status = 'returned'
          AND CASE WHEN ch.created_at < rt.returned_at
                   THEN rt.returned_at ELSE ch.created_at END < ?
        """,
        (start_text,),
    ):
        rental_id = int(row["rental_id"])
        prior[rental_id] = prior.get(rental_id, 0) + int(row["amount_cents"])
    for rental_id in sorted({owner for owner, _month in figures}):
        cumulative = prior.get(rental_id, 0)
        taxed = percent_of(max(cumulative, 0), tax_percent)
        for month in sorted(m for owner, m in figures if owner == rental_id):
            figures_entry = figures[(rental_id, month)]
            subtotal = figures_entry["subtotal_cents"]
            cumulative += subtotal
            now_taxed = percent_of(max(cumulative, 0), tax_percent)
            figures_entry["tax_cents"] = now_taxed - taxed
            taxed = now_taxed
            figures_entry["total_cents"] = subtotal + figures_entry["tax_cents"]
            figures_entry["balance_due_cents"] = (
                figures_entry["total_cents"] - figures_entry["payments_applied_cents"]
            )
    rental_ids = sorted({rental_id for rental_id, _month in figures})
    placeholders = ", ".join("?" for _ in rental_ids) or "NULL"
    rentals = store.fetch_all(
        f"""
        SELECT rt.id, rt.reservation_id, rv.customer_id, rt.deposit_held_cents,
               rt.returned_at
        FROM rentals rt JOIN reservations rv ON rv.id = rt.reservation_id
        WHERE rt.status = 'returned'
          AND ((rt.returned_at >= ? AND rt.returned_at < ?)
               OR rt.id IN ({placeholders}))
        ORDER BY rt.id
        """,  # noqa: S608
        (start_text, end_text, *rental_ids),
    )
    entries: list[dict[str, Any]] = []
    for rental in rentals:
        rental_id = int(rental["id"])
        returned_at = str(rental["returned_at"])
        return_month = returned_at[:7]
        returned_in_window = start_text <= returned_at < end_text
        months = sorted(month for owner, month in figures if owner == rental_id)
        if returned_in_window and return_month not in months:
            months.append(return_month)
            months.sort()
        for month in months:
            whole = dict(figures.get((rental_id, month), dict.fromkeys(SUM_KEYS, 0)))
            if returned_in_window and month == return_month:
                whole["deposit_held_cents"] = int(rental["deposit_held_cents"])
                whole["invoice_count"] = 1
            whole["deposit_remaining_cents"] = (
                whole["deposit_held_cents"] - whole["deposit_refunded_cents"]
            )
            entries.append(
                {
                    "id": rental_id,
                    "reservation_id": int(rental["reservation_id"]),
                    "customer_id": int(rental["customer_id"]),
                    "month": month,
                    "whole": whole,
                }
            )
    return entries


def add_invoice(target: dict[str, Any], values: Mapping[str, int]) -> None:
    """One whole invoice or line share into a month cell or total."""
    for key in SUM_KEYS:
        target[key] += values[key]


def invoice_shares(whole: Mapping[str, int], count: int) -> list[dict[str, int]]:
    """Even per-line shares of a whole invoice, remainder to line one.

    Counts are incidences, not split money: each line saw the whole
    invoice and all its charges. Derived figures follow their parts
    per line, so every scope's invoice identity holds to the cent.
    """
    shares: list[dict[str, int]] = []
    for key in SUM_KEYS:
        part, remainder = _split(whole[key], count)
        for index in range(count):
            if len(shares) == index:
                shares.append(dict.fromkeys(SUM_KEYS, 0))
            shares[index][key] = part + (remainder if index == 0 else 0)
    for share in shares:
        share["invoice_count"] = whole["invoice_count"]
        share["charge_count"] = whole["charge_count"]
        share["total_cents"] = share["subtotal_cents"] + share["tax_cents"]
        share["balance_due_cents"] = share["total_cents"] - share["payments_applied_cents"]
        share["deposit_remaining_cents"] = (
            share["deposit_held_cents"] - share["deposit_refunded_cents"]
        )
    return shares


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    scope_ids: set[int],
    tax_percent: int,
) -> dict[str, Any]:
    """Per-asset monthly invoice shares in scope, plus reconciliation."""
    start_text, end_text, segments = cohort
    rentals = invoice_entries(store, start_text, end_text, tax_percent)
    lines_by_reservation = _reservation_lines(
        store,
        INVOICE_RESERVATIONS_SQL,
        (start_text, end_text) * 3,
    )
    state = _cohort_state(segments, blank_month, SUM_KEYS)

    add = add_invoice

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        whole = rental["whole"]
        add(state.window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(state.unattributed[month], whole)
            state.stray_rentals[month].add(rental_id)
            state.stray_customers[month].add(int(rental["customer_id"]))
            continue
        shares = invoice_shares(whole, len(lines))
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
        window_invoice_count=sum(int(r["whole"]["invoice_count"]) for r in rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
