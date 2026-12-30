"""Category tax trend: monthly modelled tax per category over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the category invoice trend (derived documents cohorted by return
month): this follows the tax model of :mod:`kitward.tax_reports`
month by month per category. A charge belongs to its UTC creation
month, split evenly across its rental's lines, the sign-carrying
remainder to the first line by depot then asset code; each share
lands in the asset's category, so a mixed hire is taxed in both
categories. Rental, late, damage, cleaning and delivery charges are
taxable; ``other`` is non-taxable. Negative taxable charges are
adjustments reducing the net taxable figure.

Tax is modelled, never posted. Flooring and rounding happen per
asset-month, exactly as in the asset tax trend, and a category's
base and tax are the sums of its assets' floored cells: a
credit-heavy asset-month owes no tax and is owed no credit, and it
never shelters another asset's tax inside the same category. That
keeps category, asset and window tax reconciling to the cent under
any depot filter. Line-less charges are unattributed, never
guessed, floored per rental-month. Category/depot are current
register values; a depot filter narrows scope to lines homed there,
a category filter lists only that category at fleet rank. Every
category appears, empty included.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled. The trend is a least-squares fit of monthly
tax, exact fractions at two decimals; direction compares slope with
mean absolute tax (beyond 5%/month ``growing``/``declining``, else
``stable``), fewer than two charged months is
``insufficient_data``, momentum compares halves. Rows rank by tax,
taxable base, code; ``limit`` caps the list only. Money reconciles
exactly: scope + unattributed + out-of-scope equals every window
charge and every modelled tax cell. Scope charge counts are line
incidences; the window count is charge rows.
"""

from __future__ import annotations

from collections.abc import Mapping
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
from kitward.category_tax_trend_cohort import aggregates as _aggregates
from kitward.category_tax_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "category_tax_trend",
    "category_tax_trend_report",
    "category_tax_trend_rows",
]

_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "category",
    ("charge_count",),
    scope_counts=(("rental_count", "scope_rentals"), ("customer_count", "scope_customers")),
)


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        ("tax_growing", "tax_declining", "charge_count", "no_charges"),
        (bool(entry["charge_count"]) and not entry["tax_cents"], "no_tax_due"),
        (int(entry["taxable_adjustments_cents"]) < 0, "adjustments_present"),
        (bool(entry["non_taxable_charge_count"]), "non_taxable_present"),
        (bool(entry["base_floored"]), "base_floored"),
        (bool(entry["retired_asset_charges"]), "charges_after_retirement"),
        (not entry["registered_asset_count"], "empty_category"),
    )


def category_tax_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly modelled-tax trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows, bad tax and unknown
    filters refused; ``limit`` caps the list only."""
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
    data = _aggregates(store, start_text, end_text, segments, depot, checked_tax)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = [
            dict(monthly.get((category_id, str(s["month"]))) or _blank_month(s)) for s in segments
        ]
        category_kinds = data["kinds"].get(category_id, dict.fromkeys(_KINDS, 0))
        category_counts = data["kind_counts"].get(category_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_charges=category_id in data["retired_charges"],
                base_floored=category_id in data["floored"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                charge_asset_count=len(data["category_assets"].get(category_id, set())),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(category_kinds, _KINDS, "cents"),
                **_kind_fields(category_counts, _KINDS, "charge_count"),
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
        key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["category_code"]),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "category", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        tax_percent=checked_tax,
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        **_kind_totals(entries, _KINDS, "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(tax_percent=checked_tax, category_code=wanted, depot_code=depot),
        entries_key="categories",
    )


category_tax_trend = _scoped_single_fn(
    category_tax_trend_report,
    "category",
    "category_code",
    entries_key="categories",
    extra_keys=("tax_percent",),
)


category_tax_trend_rows = _scoped_money_rows_fn(
    "category", "tax_cents", "category_tax_trend_report", entries_key="categories"
)
