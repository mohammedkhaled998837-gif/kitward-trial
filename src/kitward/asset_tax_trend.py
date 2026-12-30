"""Asset tax trend: monthly modelled tax per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the invoice trend (derived documents cohorted by return month) and
the period tax summary (one fleet figure): this follows the tax
model of :mod:`kitward.tax_reports` month by month per asset. A
charge belongs to its UTC creation month, split evenly across its
rental's lines, the sign-carrying remainder to the first line by
depot then asset code. Rental, late, damage, cleaning and delivery
charges are taxable; ``other`` is non-taxable. Negative taxable
charges are adjustments reducing the net taxable figure.

Tax is modelled, never posted: each asset-month's taxable base is
its net taxable share floored at zero, taxed at the caller's whole
percent with ``percent_of`` rounding. Flooring and rounding happen
per asset-month (per rental-month for line-less charges), so a
month whose credits outweigh its taxable charges owes no tax and is
owed no credit, and fleet and window tax are sums of those cells --
they can differ by cents, or by a floored month, from taxing the
whole window at once. Line-less charges are unattributed, never
guessed. Depot/category are current register values and may filter
the scope; every asset in scope appears, retired/lost included.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled. The trend is a least-squares fit of monthly
tax, exact fractions at two decimals; direction compares slope with
mean absolute tax (beyond 5%/month ``growing``/``declining``, else
``stable``), fewer than two charged months is
``insufficient_data``, momentum compares halves. Rows rank by tax,
taxable base, code; ``limit`` caps the list only. Money reconciles
exactly: scope + unattributed + out-of-scope equals every window
charge and every modelled tax cell. Scope charge counts are asset
incidences; the window count is charge rows.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _checked_tax
from kitward.asset_report_support import CHARGE_KINDS as _KINDS
from kitward.asset_tax_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_tax_trend_cohort import add_share as _add_share
from kitward.asset_tax_trend_cohort import aggregates as _aggregates
from kitward.asset_tax_trend_cohort import blank_month as _blank_month
from kitward.asset_tax_trend_reading import decorate as _decorate
from kitward.asset_tax_trend_reading import reasons as _reasons
from kitward.asset_tax_trend_reading import trend as _trend
from kitward.tax_reports import finish_tax_cell as _finalise
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import Instant as Instant
from kitward.trend_support import TrendCall, trend_report
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import derived_money_report_fn as _report_fn
from kitward.trend_support import month_sums as _entry_sums
from kitward.trend_support import trend_extra_fn as _extra_fn

__all__ = [
    "_DIRECTIONS",
    "_KINDS",
    "_SUM_KEYS",
    "Instant",
    "_add_share",
    "_blank_month",
    "_decorate",
    "_finalise",
    "_trend",
    "asset_tax_trend",
    "asset_tax_trend_report",
    "asset_tax_trend_rows",
]


_scaffold = _scaffold_fn("replacement_cents", _aggregates, _blank_month, _SUM_KEYS, "charge_count",
    _extra_fn(kinds=_KINDS, kind_counts=True), moment_fn=_checked_moment,
    aggregate_extra=True)  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "tax_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_tax_percent", "%", "tax_cents", None),
        ("effective_tax_rate_percent", "%", "tax_cents", "taxable_base_cents"),
        ("tax_share_of_charges_percent", "%", "tax_cents", "charges_total_cents"),
        ("average_tax_per_taxable_charge_cents", "/", "tax_cents", "taxable_charge_count"),
        ("tax_per_rental_cents", "/", "tax_cents", "rental_count"),
    ),
    rank_keys=("tax_cents", "taxable_base_cents"),
    active_key="charge_count",
    after=lambda data, entries: {
        **_entry_sums(entries, [f"{kind}_cents" for kind in _KINDS]),
        **_entry_sums(entries, [f"{kind}_charge_count" for kind in _KINDS]),
        "window_rental_count": data["window_rental_count"],
    },
    tax_check=_checked_tax,
)


@trend_report("tax_percent", "depot_code", "category_code", "limit")
def asset_tax_trend_report(call: TrendCall) -> dict[str, Any]:
    """Monthly modelled-tax trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows, bad tax and unknown filters
    refused; ``limit`` caps the list only."""
    store, starts_at, ends_at = call.store, call.starts_at, call.ends_at
    tax_percent, depot_code, category_code = call.tax_percent, call.depot_code, call.category_code
    limit = call.limit

    return _report(store, starts_at, ends_at, depot_code, category_code, limit, tax_percent)


asset_tax_trend = _single_fn(asset_tax_trend_report, ("tax_percent", 0))


asset_tax_trend_rows = _rows_fn("tax_cents", "asset_tax_trend_report")
