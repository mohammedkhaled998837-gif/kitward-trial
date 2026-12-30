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
from kitward.asset_revenue_trend import _checked_limit, _month_segments, _require_filter
from kitward.asset_tax_trend import _KINDS, _SUM_KEYS, _decorate, _trend
from kitward.depot_tax_trend_cohort import aggregates as _aggregates
from kitward.depot_tax_trend_cohort import blank_month as _blank_month
from kitward.depot_trend_report import depot_money_trend_fn
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_window as _checked_window
from kitward.trend_support import tax_entry_fields

__all__ = ["Instant", "depot_tax_trend", "depot_tax_trend_report", "depot_tax_trend_rows"]


_reasons = _reasons_fn(
    ("tax_growing", "tax_declining", "charge_count", "no_charges"),
    lambda e: (bool(e["charge_count"]) and not e["tax_cents"], "no_tax_due"),
    lambda e: (int(e["taxable_adjustments_cents"]) < 0, "adjustments_present"),
    lambda e: (bool(e["non_taxable_charge_count"]), "non_taxable_present"),
    lambda e: (bool(e["floored_asset_month_count"]), "base_floored"),
    lambda e: (not e["active"] and bool(e["charge_count"]), "inactive_depot_charges"),
    lambda e: (not e["registered_asset_count"], "empty_depot"),
)


def _window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    # Tax is refused before the row cap, as before: window first with
    # no cap, then tax, then the cap.
    start, end, _ = _checked_window(starts_at, ends_at, None, moment_fn=_checked_moment)
    return start, end


def _entry(depot: Any, depot_id: Any, months: Any, data: Any) -> dict[str, Any]:
    depot_kinds = data["kinds"].get(depot_id, dict.fromkeys(_KINDS, 0))
    depot_counts = data["kind_counts"].get(depot_id, dict.fromkeys(_KINDS, 0))
    return dict(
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


def _entry_fields(entry: dict[str, Any], grand_tax: int) -> None:
    tax_entry_fields(entry, grand_tax, "share_of_scope_tax_percent")


def _totals(ctx: dict[str, Any]) -> dict[str, Any]:
    data, entries = ctx["data"], ctx["entries"]
    return dict(
        **_totals_head(
            "depot",
            entries,
            ctx["segments"],
            "charge_count",
            ranked=ctx["ranked"],
            top_key="charge_count",
        ),
        floored_asset_month_count=sum(int(e["floored_asset_month_count"]) for e in entries),
        tax_percent=ctx["checked_tax"],
        **_totals_sums(
            ctx["fleet_months"],
            _SUM_KEYS,
            prefixes=("unattributed",),
            outside=data["outside"],
            window=data["window"],
        ),
        **_kind_totals(entries, _KINDS, "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=ctx["direction_counts"],
    )


depot_tax_trend_report, depot_tax_trend, depot_tax_trend_rows = depot_money_trend_fn(
    name="depot_tax_trend_report",
    doc="""Monthly modelled-tax trend per depot; read-only. Bad instants,
    reversed/empty or >10-year windows, bad tax and unknown filters
    refused; ``limit`` caps the list only. A depot filter keeps
    fleet rank and fleet totals.""",
    window_fn=_window,
    checked_tax=_checked_tax,
    checked_limit=_checked_limit,
    month_segments=_month_segments,
    require_filter=_require_filter,
    aggregates=_aggregates,
    blank_month=_blank_month,
    entry_fn=_entry,
    fleet_months_fn=_scoped_fleet_months_fn(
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
    ),
    scope_key="tax_cents",
    decorate=_decorate,
    trend=_trend,
    entry_fields=_entry_fields,
    reasons=_reasons,
    rank_key=lambda e: (-int(e["tax_cents"]), -int(e["taxable_base_cents"]), e["depot_code"]),
    totals_fn=_totals,
    rows_key="tax_cents",
)
