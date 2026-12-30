"""Kit tax trend: monthly modelled tax per kit over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the kit invoice trend (derived documents cohorted by return month,
tax on the whole subtotal) and the kit charge trend (what charges
are made of): this follows the tax model of
:mod:`kitward.tax_reports` month by month per kit. A charge belongs
to its UTC creation month, split evenly across its rental's lines,
the sign-carrying remainder to the first line by depot then asset
code. Rental, late, damage, cleaning and delivery charges are
taxable; ``other`` is non-taxable and never enters the base.
Negative taxable charges are adjustments reducing the net taxable
figure.

Each line's share lands in full in every kit containing that asset
under the current register, so a shared component counts in each of
its kits and kit figures are kit-attributed, never a partition of
the window. Tax is modelled, never posted: each kit-month's taxable
base is its net taxable share floored at zero, taxed at the
caller's whole percent with ``percent_of`` rounding, so a month
whose credits outweigh its taxable charges owes no tax and is owed
no credit, and attributed tax is a sum of floored kit-months -- it
can differ from taxing the whole window, or each component, at
once. Beside the attributed figures, ``distinct_*`` counts each
share on a kitted asset once, ``unkitted_*`` the shares on assets
in no kit and ``unattributed_*`` line-less charges; those three
floor per asset-month (per rental-month line-less), so they
reconcile exactly to every window charge and modelled tax cell,
matching the asset tax trend's window. A charge touches a kit when
any line names a component; it is whole when its lines include
every component, partial otherwise. Charge counts are component
incidences. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly tax, exact
fractions at two decimals; direction beyond 5%/month of mean
absolute tax, fewer than two charged months ``insufficient_data``,
momentum compares halves. Every registered kit appears, empty
included; rank by tax, taxable base, code, a kit filter keeps the
fleet rank and ``limit`` caps the list only. Fleet months and
totals always cover every kit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _blank_month, _decorate, _trend
from kitward.kit_tax_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_tax_trend_cohort import aggregates as _aggregates
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import decorate_entries as _decorate_entries
from kitward.kit_trend_report import kit_tax_trend_report_fn as _kit_tax_trend_report_fn
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import tax_entry_fields

Instant = datetime | str

__all__ = ["Instant", "kit_tax_trend", "kit_tax_trend_report", "kit_tax_trend_rows"]


_reasons = _reasons_fn(
    ("tax_growing", "tax_declining", "charge_count", "no_charges"),
    lambda e: (bool(e["charge_count"]) and not e["tax_cents"], "no_tax_due"),
    lambda e: (int(e["taxable_adjustments_cents"]) < 0, "adjustments_present"),
    lambda e: (bool(e["non_taxable_charge_count"]), "non_taxable_present"),
    lambda e: (any(int(m["net_taxable_cents"]) < 0 for m in e["months"]), "base_floored"),
    lambda e: (bool(e["charge_count"]) and not e["whole_charge_count"], "never_whole"),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


_entry = _kit_entry_fn(
    counts=(("rental_count", "kit_rentals"), ("customer_count", "kit_customers")),
    whole=("whole_charge_count", "partial_charge_count"),
    sum_keys=_SUM_KEYS,
    kinds=(_KINDS, 0),
)


def _finish(
    entries: MonthRows,
    fleet_months: MonthRows,
    data: TrendData,
    segments: MonthRows,
    checked_tax: Any,
) -> tuple[MonthRows, TrendData]:
    attributed_tax = [int(fleet["tax_cents"]) for fleet in fleet_months]
    grand_tax = sum(attributed_tax)

    def _fill(entry: TrendData) -> None:
        tax_entry_fields(entry, grand_tax, "share_of_attributed_tax_percent")

    _decorate_entries(
        entries, fleet_months, _decorate, _trend, attributed_tax, "tax", _reasons, _fill
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["kit_code"]),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "charge_count", empty=True),
        tax_percent=checked_tax,
        **_totals_sums(fleet_months, _SUM_KEYS, prefixes=_PREFIXES, window=window),
        **_kind_totals(entries, _KINDS, "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return ranked, totals


_DOC = """Monthly modelled-tax trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows and bad tax refused;
    ``kit_code`` lists only that kit at its fleet rank (unknown
    ``kit_not_found``); ``limit`` caps the list only."""


kit_tax_trend_report, kit_tax_trend, kit_tax_trend_rows = _kit_tax_trend_report_fn(
    "kit_tax_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("charge_count",),
    _aggregates,
    _entry,
    _finish,
    "tax_cents",
    fleet_kwargs=dict(beside_prefixes=_PREFIXES),
    defaults=("whole_charge_count", "partial_charge_count", "customer_count"),
    checked_window=True,
)
