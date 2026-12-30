"""Cohort loading for the category invoice trend report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS, _invoice_figures
from kitward.asset_revenue_trend import _split
from kitward.scoped_trend_support import finish_nested_seen_counts, scoped_blank_month_fn
from kitward.store import Store

blank_month = scoped_blank_month_fn(_SUM_KEYS, ("rental_count", "customer_count", "asset_count"))


def aggregates(
    store: Store,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    depot: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-category monthly invoice shares in scope, plus reconciliation."""
    blank = {str(segment["month"]): segment for segment in segments}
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
    figures = _invoice_figures(store, start_text, end_text, tax_percent)
    # reservation_id -> (asset_id, category_id, depot_code, status) lines.
    lines_by_reservation: dict[int, list[tuple[int, int, str, str]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.category_id, a.status,
               d.code AS depot_code
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id JOIN depots d ON d.id = a.depot_id
        WHERE rl.reservation_id IN (SELECT reservation_id FROM rentals
            WHERE status = 'returned' AND returned_at >= ? AND returned_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        line = (
            int(row["asset_id"]),
            int(row["category_id"]),
            str(row["depot_code"]),
            str(row["status"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    category_rentals: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    retired_invoices: set[int] = set()
    scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: blank_month(segment) for month, segment in blank.items()}
    stray: dict[str, dict[str, set[int]]] = {m: {"rental": set(), "customer": set()} for m in blank}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)

    def add(target: dict[str, Any], values: Mapping[str, int]) -> None:
        for key in _SUM_KEYS:
            target[key] += values[key]

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        held = int(rental["deposit_held_cents"])
        whole = dict(figures.get(rental_id, dict.fromkeys(_SUM_KEYS, 0)))
        whole["deposit_held_cents"] = held
        whole["deposit_remaining_cents"] = held - whole["deposit_refunded_cents"]
        whole["invoice_count"] = 1
        add(window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(unattributed[month], whole)
            stray[month]["rental"].add(rental_id)
            stray[month]["customer"].add(int(rental["customer_id"]))
            continue
        shares: list[dict[str, int]] = []
        for key in _SUM_KEYS:
            part, remainder = _split(whole[key], len(lines))
            for index in range(len(lines)):
                if len(shares) == index:
                    shares.append(dict.fromkeys(_SUM_KEYS, 0))
                shares[index][key] = part + (remainder if index == 0 else 0)
        # Counts are incidences, not split money: each line saw the
        # whole invoice and all its charges.
        for share in shares:
            share["invoice_count"] = 1
            share["charge_count"] = whole["charge_count"]
            # Derived figures follow their parts per line, so every
            # category's invoice identity holds to the cent.
            share["total_cents"] = share["subtotal_cents"] + share["tax_cents"]
            share["balance_due_cents"] = share["total_cents"] - share["payments_applied_cents"]
            share["deposit_remaining_cents"] = (
                share["deposit_held_cents"] - share["deposit_refunded_cents"]
            )
        for (asset_id, category_id, line_depot, status), share in zip(lines, shares, strict=True):
            if depot is not None and line_depot != depot:
                add(outside, share)
                continue
            if status in ("retired", "lost"):
                retired_invoices.add(category_id)
            cell = monthly.setdefault((category_id, month), blank_month(blank[month]))
            add(cell, share)
            cell_seen = seen.setdefault(
                (category_id, month), {"rental": set(), "customer": set(), "asset": set()}
            )
            cell_seen["rental"].add(rental_id)
            cell_seen["customer"].add(int(rental["customer_id"]))
            cell_seen["asset"].add(asset_id)
            category_rentals.setdefault(category_id, set()).add(rental_id)
            category_assets.setdefault(category_id, set()).add(asset_id)
            scope_rentals_by_month[month].add(rental_id)
    finish_nested_seen_counts(monthly, seen, ("rental", "customer", "asset"))
    finish_nested_seen_counts(unattributed, stray, ("rental", "customer"))
    still_out = store.fetch_one(
        "SELECT COUNT(*) AS n FROM rentals WHERE status = 'out' AND checked_out_at < ?",
        (end_text,),
    )
    return dict(
        monthly=monthly,
        category_rentals=category_rentals,
        category_assets=category_assets,
        retired_invoices=retired_invoices,
        scope_rentals_by_month=scope_rentals_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_invoice_count=len(rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
