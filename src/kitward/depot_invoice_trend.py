"""Depot invoice trend: monthly invoiced totals per depot over time.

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
first line by depot then asset code; each share lands at the depot
the asset is homed at, so a cross-depot hire invoices both depots.
Line-less rentals are unattributed, never guessed. Depot/category are
current register values; a category filter narrows scope to lines in
that category, a depot filter lists only that depot at fleet rank.
Every depot appears, inactive included. Months zero-filled, partial
months ``complete: False``, never scaled. Trend: least-squares fit of
monthly totals, exact fractions at two decimals; direction beyond
5%/month of mean absolute total, fewer than two invoiced months
``insufficient_data``, momentum compares halves. Rank by total,
balance due, code; ``limit`` caps the list only. Money reconciles:
scope + unattributed + out-of-scope equals every window invoice.
Scope counts are line incidences; the window invoice count is
rentals.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import (
    _SUM_KEYS,
    _blank_month,
    _checked_tax,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import (
    _checked_limit,
    _month_segments,
    _require_filter,
)
from kitward.depot_booking_trend_entry import registered_entry as _registered_entry
from kitward.depot_invoice_trend_cohort import aggregates as _aggregates
from kitward.depot_trend_report import depot_money_trend_fn
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import invoice_entry_fields, require_window_cap

Instant = datetime | str

__all__ = [
    "Instant",
    "depot_invoice_trend",
    "depot_invoice_trend_report",
    "depot_invoice_trend_rows",
]


_reasons = _reasons_fn(
    ("invoicing_growing", "invoicing_declining", "invoice_count", "no_invoices"),
    lambda e: (int(e["balance_due_cents"]) > 0, "unpaid_balance"),
    lambda e: (int(e["balance_due_cents"]) < 0, "overpaid"),
    lambda e: (int(e["adjustments_cents"]) < 0, "credits_present"),
    lambda e: (int(e["deposit_remaining_cents"]) > 0, "custody_remaining"),
    lambda e: (not e["active"] and bool(e["invoice_count"]), "inactive_depot_invoices"),
)


def _window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    start, end = _ordered_window(starts_at, ends_at, _checked_moment)
    require_window_cap(start, end)
    return start, end


def _entry(depot: Any, depot_id: Any, months: Any, data: Any) -> dict[str, Any]:
    return dict(
        **_registered_entry(depot, months, data, depot_id, "invoiced_asset_count"),
        **_month_sums(months, _SUM_KEYS),
    )


def _entry_fields(entry: dict[str, Any], grand_total: int) -> None:
    invoice_entry_fields(entry, grand_total, "share_of_scope_total_percent")


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    data = ctx["data"]
    return dict(
        **_totals_head(
            "depot",
            ctx["entries"],
            ctx["segments"],
            "invoice_count",
            ranked=ctx["ranked"],
            top_key="invoice_count",
        ),
        tax_percent=ctx["checked_tax"],
        **_totals_sums(
            ctx["fleet_months"],
            _SUM_KEYS,
            prefixes=("unattributed",),
            outside=data["outside"],
            window=data["window"],
        ),
        still_out_rental_count=data["still_out_rental_count"],
        direction_counts=ctx["direction_counts"],
    )


depot_invoice_trend_report, depot_invoice_trend, depot_invoice_trend_rows = depot_money_trend_fn(
    name="depot_invoice_trend_report",
    doc="""Monthly invoiced-total trend per depot; read-only. Bad instants,
    reversed/empty or >10-year windows, bad tax and unknown filters
    refused; ``limit`` caps the list only.""",
    window_fn=_window,
    checked_tax=_checked_tax,
    checked_limit=_checked_limit,
    month_segments=_month_segments,
    require_filter=_require_filter,
    aggregates=_aggregates,
    blank_month=_blank_month,
    defaults=("asset_count",),
    entry_fn=_entry,
    fleet_months_fn=_scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "depot", ("invoice_count",)),
    scope_key="total_cents",
    decorate=_decorate,
    trend=_trend,
    entry_fields=_entry_fields,
    reasons=_reasons,
    rank_key=lambda e: (-int(e["total_cents"]), -int(e["balance_due_cents"]), e["depot_code"]),
    totals_fn=_totals,
    rows_key="total_cents",
)
