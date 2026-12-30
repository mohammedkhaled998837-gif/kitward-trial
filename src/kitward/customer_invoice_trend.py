"""Customer invoice trend: monthly invoiced totals per customer.

Read-only, half-open window ``[starts_at, ends_at)``. An invoice is a
document derived from a rental (see :mod:`kitward.invoices`), not a
stored row, so movements recorded before the return cohort by UTC
return month -- when the hire became invoiceable in full -- and a
movement recorded after the return (a cancellation, recreation,
discount or late payment) counts in its own month, so a closed
month's reported total never changes afterwards: subtotal from the
month's charges, tax at the caller's whole percent on a positive
subtotal only, payments applied net of ordinary refunds with deposit
custody never settling, balance due, and custody held/refunded/
remaining beside it. Rentals still out are counted beside totals.

The whole invoice belongs to the reservation's customer, line-less
rentals included; nothing is split or guessed. Depot/category
filters scope by the rental's first line (depot then asset code),
current register values; excluded invoices total beside scope as
out-of-scope, so scope + out-of-scope equals every window invoice.
Every registered customer appears, blocked flagged. Months
zero-filled, partial months ``complete: False``, never scaled.
Trend: least-squares fit of monthly totals, exact fractions at two
decimals; direction beyond 5%/month of mean absolute total, fewer
than two invoiced months ``insufficient_data``, momentum compares
halves. Rank by total, balance due, code; ``limit`` caps the list
only.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _SUM_KEYS, _blank_month, _checked_tax, _decorate, _trend
from kitward.asset_revenue_trend import _checked_limit, _month_segments, _percent, _require_filter
from kitward.customer_invoice_trend_cohort import aggregates as _aggregates
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall, require_window_cap, trend_report
from kitward.validation import require_code

_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "customer", ("invoice_count",), pop=("asset_count", "customer_count")
)


@trend_report("tax_percent", "customer_code", "depot_code", "category_code", "limit")
def customer_invoice_trend_report(call: TrendCall) -> dict[str, Any]:
    """Monthly invoiced-total trend per customer; read-only. Bad
    instants, reversed/empty or >10-year windows, bad tax and unknown
    filters refused; ``limit`` caps the list only. A customer filter
    keeps fleet rank."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    tax_percent, customer_code, depot_code = call.tax_percent, call.customer_code, call.depot_code
    category_code, limit = call.category_code, call.limit
    start, end = _ordered_window(starts_at, ends_at, _checked_moment)
    require_window_cap(start, end)
    checked_tax = _checked_tax(tax_percent)
    checked_limit = _checked_limit(limit)
    wanted = require_code(customer_code, field="customer") if customer_code is not None else None
    if (
        wanted is not None
        and store.fetch_one("SELECT code FROM customers WHERE code = ?", (wanted,)) is None
    ):
        raise NotFoundError(f"customer {wanted!r} does not exist", code="customer_not_found")
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    data = _aggregates(
        store, _CohortWindow(start_text, end_text, segments), depot, category, checked_tax
    )
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month
    ):
        for month in months:
            month["asset_count"] = month.pop("customer_count")
        entries.append(
            dict(
                **_customer_entry_head(customer),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                months=months,
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_totals = [int(fleet["total_cents"]) for fleet in fleet_months]
    grand_total = sum(scope_totals)
    for entry in entries:
        _decorate(entry["months"], scope_totals)
        entry.update(_trend(entry["months"]))
        total = int(entry["total_cents"])
        invoices = int(entry["invoice_count"])
        entry["share_of_scope_total_percent"] = _percent(total, grand_total)
        entry["collection_rate_percent"] = _percent(int(entry["payments_applied_cents"]), total)
        entry["balance_share_percent"] = _percent(int(entry["balance_due_cents"]), total)
        entry["average_invoice_total_cents"] = _per_unit(total, invoices)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["total_cents"]), -int(e["balance_due_cents"]), e["customer_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head("customer", entries, segments, "invoice_count"),
        tax_percent=checked_tax,
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        still_out_rental_count=data["still_out_rental_count"],
        direction_counts=direction_counts,
    )
    return _scoped_report(
        ranked,
        code_key="customer_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(
            tax_percent=checked_tax, customer_code=wanted, depot_code=depot, category_code=category
        ),
    )


_reasons = _reasons_fn(
    ("invoicing_growing", "invoicing_declining", "invoice_count", "no_invoices"),
    lambda e: (int(e["balance_due_cents"]) > 0, "unpaid_balance"),
    lambda e: (int(e["balance_due_cents"]) < 0, "overpaid"),
    lambda e: (int(e["adjustments_cents"]) < 0, "credits_present"),
    lambda e: (int(e["deposit_remaining_cents"]) > 0, "custody_remaining"),
    lambda e: (bool(e["blocked"]) and bool(e["invoice_count"]), "blocked_customer"),
)


def customer_invoice_trend(
    store: Store,
    customer_code: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    depot_code: str | None = None,
    category_code: str | None = None,
) -> dict[str, Any]:
    """One customer's entry at fleet rank, with fleet months/totals."""
    return _money_single(
        customer_invoice_trend_report,
        store,
        starts_at,
        ends_at,
        customer_code,
        kwargs=dict(tax_percent=tax_percent, depot_code=depot_code, category_code=category_code),
        extra_keys=("tax_percent",),
    )


customer_invoice_trend_rows = _scoped_money_rows_fn(
    "customer", "total_cents", "customer_invoice_trend_report"
)
