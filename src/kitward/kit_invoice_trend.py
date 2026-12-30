"""Kit invoice trend: monthly invoiced totals per kit over time.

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
first line by depot then asset code. Each line's share lands in full
in every kit containing that asset under the current register, so a
shared component counts in each of its kits and kit figures are
kit-attributed, never a partition of the window. Beside them,
``distinct_*`` counts each share on a kitted asset once,
``unkitted_*`` the shares on assets in no kit, and ``unattributed_*``
line-less rentals, so distinct plus unkitted plus unattributed
reconciles to every window invoice. An invoice touches a kit when any
line names a component; it is whole when its lines include every
component, partial otherwise. Invoice and charge counts are component
incidences. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly totals, exact
fractions at two decimals; direction beyond 5%/month of mean absolute
total, fewer than two invoiced months ``insufficient_data``, momentum
compares halves. Every registered kit appears, empty included; rank
by total, balance due, code, a kit filter keeps the fleet rank and
``limit`` caps the list only. Fleet months and totals always cover
every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_invoice_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.kit_invoice_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_invoice_trend_cohort import aggregates as _aggregates
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import decorate_entries as _decorate_entries
from kitward.kit_trend_report import kit_tax_trend_report_fn as _kit_tax_trend_report_fn
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import invoice_entry_fields

Instant = datetime | str


_reasons = _reasons_fn(
    ("invoicing_growing", "invoicing_declining", "invoice_count", "no_invoices"),
    lambda e: (int(e["balance_due_cents"]) > 0, "unpaid_balance"),
    lambda e: (int(e["balance_due_cents"]) < 0, "overpaid"),
    lambda e: (int(e["adjustments_cents"]) < 0, "credits_present"),
    lambda e: (int(e["deposit_remaining_cents"]) > 0, "custody_remaining"),
    lambda e: (bool(e["invoice_count"]) and not e["whole_invoice_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


_entry = _kit_entry_fn(
    counts=(("rental_count", "kit_rentals"), ("customer_count", "kit_customers")),
    whole=("whole_invoice_count", "partial_invoice_count"),
    sum_keys=_SUM_KEYS,
)


def _finish(
    entries: MonthRows,
    fleet_months: MonthRows,
    data: TrendData,
    segments: MonthRows,
    checked_tax: Any,
) -> tuple[MonthRows, TrendData]:
    attributed_totals = [int(fleet["total_cents"]) for fleet in fleet_months]
    grand_total = sum(attributed_totals)

    def _fill(entry: TrendData) -> None:
        invoice_entry_fields(entry, grand_total, "share_of_attributed_total_percent")

    _decorate_entries(
        entries, fleet_months, _decorate, _trend, attributed_totals, "total", _reasons, _fill
    )
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["total_cents"]), -int(e["balance_due_cents"]), e["kit_code"]),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "invoice_count", empty=True),
        tax_percent=checked_tax,
        **_totals_sums(fleet_months, _SUM_KEYS, prefixes=_PREFIXES, window=window),
        still_out_rental_count=data["still_out_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return ranked, totals


_DOC = """Monthly invoiced-total trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows and bad tax refused;
    ``kit_code`` lists only that kit at its fleet rank (unknown
    ``kit_not_found``); ``limit`` caps the list only."""


kit_invoice_trend_report, kit_invoice_trend, kit_invoice_trend_rows = _kit_tax_trend_report_fn(
    "kit_invoice_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("invoice_count",),
    _aggregates,
    _entry,
    _finish,
    "total_cents",
    fleet_kwargs=dict(beside_prefixes=_PREFIXES),
    defaults=("whole_invoice_count", "partial_invoice_count", "customer_count"),
    checked_window=False,
)
