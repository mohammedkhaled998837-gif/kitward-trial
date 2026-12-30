"""Depot tax trend: monthly modelled tax per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the depot invoice trend (derived documents cohorted by return
month, tax on the whole subtotal) and the period tax summary (one
fleet figure): this follows the tax model of
:mod:`kitward.tax_reports` month by month per depot. A charge
belongs to its UTC creation month, split evenly across its
rental's lines, the sign-carrying remainder to the first line by
depot then asset code; each share lands at the depot the asset is
homed at, so a cross-depot hire is taxed at both depots. Rental,
late, damage, cleaning and delivery charges are taxable; ``other``
is non-taxable. Negative taxable charges are adjustments reducing
the net taxable figure.

Tax is modelled, never posted. Flooring and rounding happen per
asset-month, exactly as in the asset tax trend: an asset-month's
taxable base is its net taxable share floored at zero, taxed at
the caller's whole percent with ``percent_of`` rounding, and the
depot figure is the sum of its assets' cells. A credit-heavy
asset-month therefore owes no tax and is owed no credit, and does
not shelter another asset's taxable month at the same depot; depot
tax reconciles to the asset report asset by asset. Line-less
charges are unattributed, floored per rental-month, never guessed.
Depot/category are current register values: a category filter
narrows scope to lines in that category (excluded shares beside
scope as out-of-scope, floored on the same asset-month basis, so
window tax never depends on the filter), a depot filter lists only
that depot at fleet rank. Every depot appears, inactive included.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled. The trend is a least-squares fit of monthly
tax, exact fractions at two decimals; direction compares slope
with mean absolute tax (beyond 5%/month ``growing``/``declining``,
else ``stable``), fewer than two charged months is
``insufficient_data``, momentum compares halves. Rows rank by tax,
taxable base, code; ``limit`` caps the list only. Money reconciles
exactly: scope + unattributed + out-of-scope equals every window
charge and every modelled tax cell. Scope charge counts are line
incidences; the window count is charge rows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _checked_tax
from kitward.asset_revenue_trend import (
    _checked_limit,
    _month_segments,
    _percent,
    _require_filter,
)
from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _decorate, _trend
from kitward.depot_tax_trend_cohort import aggregates as _aggregates
from kitward.depot_tax_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_window as _checked_window
from kitward.validation import require_code

Instant = datetime | str

__all__ = ["Instant", "depot_tax_trend", "depot_tax_trend_report", "depot_tax_trend_rows"]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "depot",
    ("charge_count",),
    scope_counts=(
        ("rental_count", "scope_rentals_by_month"),
        ("customer_count", "scope_customers_by_month"),
        ("asset_count", "scope_assets_by_month"),
    ),
    entry_sum_keys=(),
)


def depot_tax_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly modelled-tax trend per depot; read-only. Bad instants,
    reversed/empty or >10-year windows, bad tax and unknown filters
    refused; ``limit`` caps the list only. A depot filter keeps
    fleet rank and fleet totals."""
    # Tax is refused before the row cap, as before: window first with
    # no cap, then tax, then the cap.
    start, end, _ = _checked_window(starts_at, ends_at, None, moment_fn=_checked_moment)
    checked_tax = _checked_tax(tax_percent)
    checked_limit = _checked_limit(limit)
    wanted = None if depot_code is None else require_code(depot_code, field="depot_code")
    category = _require_filter(store, category_code, field="category")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    depots = _depot_register(store, "asset_count")
    _require_known_code(
        depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, category, checked_tax)
    entries: list[dict[str, Any]] = []
    for depot, depot_id, months in _entity_month_rows(depots, data, segments, _blank_month):
        depot_kinds = data["kinds"].get(depot_id, dict.fromkeys(_KINDS, 0))
        depot_counts = data["kind_counts"].get(depot_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_depot_entry_head(depot),
                registered_asset_count=int(depot["asset_count"]),
                charged_asset_count=len(data["depot_assets"].get(depot_id, set())),
                floored_asset_month_count=data["floored"].get(depot_id, 0),
                months=months,
                rental_count=len(data["depot_rentals"].get(depot_id, set())),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(depot_kinds, _KINDS, "cents"),
                **_kind_fields(depot_counts, _KINDS, "charge_count"),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_tax = [int(fleet["tax_cents"]) for fleet in fleet_months]
    grand_tax = sum(scope_tax)
    for entry in entries:
        _decorate(entry["months"], scope_tax)
        entry.update(_trend(entry["months"]))
        tax = int(entry["tax_cents"])
        taxable = int(entry["taxable_charge_count"])
        entry["share_of_scope_tax_percent"] = _percent(tax, grand_tax)
        entry["effective_tax_rate_percent"] = _percent(tax, int(entry["taxable_base_cents"]))
        entry["tax_share_of_charges_percent"] = _percent(tax, int(entry["charges_total_cents"]))
        entry["average_tax_per_taxable_charge_cents"] = _per_unit(tax, taxable)
        rentals = int(entry["rental_count"])
        entry["tax_per_rental_cents"] = _per_unit(tax, rentals)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["depot_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "depot", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        floored_asset_month_count=sum(int(e["floored_asset_month_count"]) for e in entries),
        tax_percent=checked_tax,
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        **_kind_totals(entries, _KINDS, "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _scoped_report(
        ranked,
        code_key="depot_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(tax_percent=checked_tax, depot_code=wanted, category_code=category),
    )


_reasons = _reasons_fn(
    ("tax_growing", "tax_declining", "charge_count", "no_charges"),
    lambda e: (bool(e["charge_count"]) and not e["tax_cents"], "no_tax_due"),
    lambda e: (int(e["taxable_adjustments_cents"]) < 0, "adjustments_present"),
    lambda e: (bool(e["non_taxable_charge_count"]), "non_taxable_present"),
    lambda e: (bool(e["floored_asset_month_count"]), "base_floored"),
    lambda e: (not e["active"] and bool(e["charge_count"]), "inactive_depot_charges"),
    lambda e: (not e["registered_asset_count"], "empty_depot"),
)


depot_tax_trend = _scoped_single_fn(
    depot_tax_trend_report, "depot", "depot_code", extra_keys=("tax_percent",)
)


depot_tax_trend_rows = _scoped_money_rows_fn("depot", "tax_cents", "depot_tax_trend_report")
