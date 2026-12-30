"""Category invoice trend: monthly invoiced totals per category.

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

Figures split evenly across lines, sign-carrying remainder to the
first line by depot then asset code; each line's share lands in the
asset's category, so a mixed hire invoices in both categories.
Line-less rentals are unattributed, never guessed. Category/depot are
current register values; a depot filter narrows scope to lines homed
there, a category filter lists only that category at fleet rank.
Every category appears, empty included. Months zero-filled, partial
months ``complete: False``, never scaled. Trend: least-squares fit
of monthly totals, exact fractions at two decimals; direction beyond
5%/month of mean absolute total, fewer than two invoiced months
``insufficient_data``, momentum compares halves. Rank by total,
balance due, code; ``limit`` caps the list only. Money reconciles:
scope + unattributed + out-of-scope equals every window invoice.
Scope counts are line incidences; the window invoice count is rentals.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _SUM_KEYS, _checked_tax, _decorate, _trend
from kitward.asset_revenue_trend import _checked_limit, _month_segments, _percent, _require_filter
from kitward.category_invoice_trend_cohort import aggregates as _aggregates
from kitward.category_invoice_trend_cohort import blank_month as _blank_month
from kitward.category_trend_support import category_entry_months as _category_entry_months
from kitward.category_trend_support import category_money_close as _category_money_close
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.timeparse import format_instant
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall, require_window_cap, trend_report
from kitward.validation import require_code

__all__ = [
    "Instant",
    "category_invoice_trend",
    "category_invoice_trend_report",
    "category_invoice_trend_rows",
]

_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "category", ("invoice_count",))


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        ("invoicing_growing", "invoicing_declining", "invoice_count", "no_invoices"),
        (int(entry["balance_due_cents"]) > 0, "unpaid_balance"),
        (int(entry["balance_due_cents"]) < 0, "overpaid"),
        (int(entry["adjustments_cents"]) < 0, "credits_present"),
        (int(entry["deposit_remaining_cents"]) > 0, "custody_remaining"),
        (bool(entry["retired_asset_invoices"]), "invoices_after_retirement"),
        (not entry["registered_asset_count"], "empty_category"),
    )


@trend_report("tax_percent", "category_code", "depot_code", "limit")
def category_invoice_trend_report(call: TrendCall) -> dict[str, Any]:
    """Monthly invoiced-total trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows, bad tax and unknown
    filters refused; ``limit`` caps the list only."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    tax_percent, category_code, depot_code = call.tax_percent, call.category_code, call.depot_code
    limit = call.limit
    start, end = _ordered_window(starts_at, ends_at, _checked_moment)
    require_window_cap(start, end)
    checked_tax = _checked_tax(tax_percent)
    checked_limit = _checked_limit(limit)
    wanted = None if category_code is None else require_code(category_code, field="category_code")
    depot = _require_filter(store, depot_code, field="depot")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    categories = _category_register(store)
    _require_known_code(
        categories, wanted, message=f"category {wanted!r} does not exist", code="category_not_found"
    )
    data = _aggregates(store, _CohortWindow(start_text, end_text, segments), depot, checked_tax)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = _category_entry_months(monthly, category_id, segments, _blank_month)
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_invoices=category_id in data["retired_invoices"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                invoice_asset_count=len(data["category_assets"].get(category_id, set())),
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
        key=lambda e: (-int(e["total_cents"]), -int(e["balance_due_cents"]), e["category_code"]),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "category", entries, segments, "invoice_count", ranked=ranked, top_key="invoice_count"
        ),
        tax_percent=checked_tax,
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        still_out_rental_count=data["still_out_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return _category_money_close(
        ranked,
        wanted,
        checked_limit,
        start_text,
        end_text,
        segments,
        fleet_months,
        totals,
        depot,
        head=dict(tax_percent=checked_tax, category_code=wanted, depot_code=depot),
    )


category_invoice_trend = _scoped_single_fn(
    category_invoice_trend_report,
    "category",
    "category_code",
    entries_key="categories",
    extra_keys=("tax_percent",),
)


category_invoice_trend_rows = _scoped_money_rows_fn(
    "category", "total_cents", "category_invoice_trend_report", entries_key="categories"
)
