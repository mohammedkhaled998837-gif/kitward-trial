"""Cohort loading for the category invoice trend report."""

from __future__ import annotations

from typing import Any

from kitward.asset_invoice_trend import _SUM_KEYS
from kitward.asset_invoice_trend_cohort import (
    INVOICE_RESERVATIONS_SQL,
    add_invoice,
    invoice_entries,
    invoice_shares,
)
from kitward.category_trend_support import category_reservation_lines as _category_reservation_lines
from kitward.scoped_trend_support import finish_nested_seen_counts, scoped_blank_month_fn
from kitward.store import Store
from kitward.trend_support import CohortWindow as _CohortWindow

blank_month = scoped_blank_month_fn(_SUM_KEYS, ("rental_count", "customer_count", "asset_count"))


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    depot: str | None,
    tax_percent: int,
) -> dict[str, Any]:
    """Per-category monthly invoice shares in scope, plus reconciliation."""
    start_text, end_text, segments = cohort
    blank = {str(segment["month"]): segment for segment in segments}
    rentals = invoice_entries(store, start_text, end_text, tax_percent)
    # reservation_id -> (asset_id, category_id, depot_code, status) lines.
    lines_by_reservation = _category_reservation_lines(
        store,
        INVOICE_RESERVATIONS_SQL,
        (start_text, end_text) * 3,
    )
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    seen: dict[tuple[int, str], dict[str, set[int]]] = {}
    category_rentals: dict[int, set[int]] = {}
    category_assets: dict[int, set[int]] = {}
    retired_invoices: set[int] = set()
    scope_rentals_by_month: dict[str, set[int]] = {month: set() for month in blank}
    unattributed = {month: blank_month(segment) for month, segment in blank.items()}
    stray: dict[str, dict[str, set[int]]] = {m: {"rental": set(), "customer": set()} for m in blank}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)

    add = add_invoice

    for rental in rentals:
        rental_id, month = int(rental["id"]), str(rental["month"])
        whole = rental["whole"]
        add(window, whole)
        lines = lines_by_reservation.get(int(rental["reservation_id"]), [])
        if not lines:
            add(unattributed[month], whole)
            stray[month]["rental"].add(rental_id)
            stray[month]["customer"].add(int(rental["customer_id"]))
            continue
        shares = invoice_shares(whole, len(lines))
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
        window_invoice_count=sum(int(r["whole"]["invoice_count"]) for r in rentals),
        still_out_rental_count=int(still_out["n"]) if still_out else 0,
    )
