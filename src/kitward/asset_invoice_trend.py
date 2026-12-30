"""Asset invoice trend: monthly invoiced totals per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. An invoice is a
document derived from a rental (see :mod:`kitward.invoices`), not a
stored row, so rentals cohort by UTC return month -- when the hire
became invoiceable in full -- valued exactly as ``build_invoice``
would today: subtotal from all charges, tax at the caller's whole
percent on a positive subtotal only, payments applied net of ordinary
refunds with deposit custody never settling, balance due, and custody
held/refunded/remaining beside it. Charges or payments recorded after
the return still count in the return month; that is the honest limit
of a derived document. Rentals still out are counted beside totals.

Figures split evenly across lines, sign-carrying remainder to the
first line by depot then asset code; line-less rentals are
unattributed, never guessed. Depot/category are current register
values and may filter scope; every scoped asset appears, retired/lost
included. Months zero-filled, partial months ``complete: False``,
never scaled. Trend: least-squares fit of monthly totals, exact
fractions at two decimals; direction beyond 5%/month of mean absolute
total, fewer than two invoiced months ``insufficient_data``, momentum
compares halves. Rank by total, balance due, code; ``limit`` caps the
list only. Money reconciles: scope + unattributed + out-of-scope
equals every window invoice. Scope counts are asset incidences; the
window invoice count is rentals.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend_cohort import MONEY_KEYS as _MONEY_KEYS
from kitward.asset_invoice_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_invoice_trend_cohort import aggregates as _aggregates
from kitward.asset_invoice_trend_cohort import blank_month as _blank_month
from kitward.asset_invoice_trend_cohort import invoice_figures as _invoice_figures
from kitward.asset_invoice_trend_reading import decorate as _decorate
from kitward.asset_invoice_trend_reading import reasons as _reasons
from kitward.asset_invoice_trend_reading import trend as _trend
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import derived_money_report_fn as _report_fn
from kitward.trend_support import trend_extra_fn as _extra_fn

Instant = datetime | str

__all__ = [
    "_DIRECTIONS",
    "_MONEY_KEYS",
    "_SUM_KEYS",
    "Instant",
    "_aggregates",
    "_blank_month",
    "_checked_tax",
    "_decorate",
    "_invoice_figures",
    "_trend",
    "asset_invoice_trend",
    "asset_invoice_trend_report",
    "asset_invoice_trend_rows",
]


def _checked_tax(value: int) -> int:
    # Hand-checked: formatting an absurd integer would crash raw.
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100:
        raise ValidationError("tax_percent must be a whole percent 0 to 100", code="bad_int")
    return value


_scaffold = _scaffold_fn(
    "replacement_cents", _aggregates, _blank_month, _SUM_KEYS, "invoice_count",
    _extra_fn(), moment_fn=_checked_moment, aggregate_extra=True)  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "total_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_total_percent", "%", "total_cents", None),
        ("collection_rate_percent", "%", "payments_applied_cents", "total_cents"),
        ("balance_share_percent", "%", "balance_due_cents", "total_cents"),
        ("average_invoice_total_cents", "/", "total_cents", "invoice_count"),
    ),
    rank_keys=("total_cents", "balance_due_cents"),
    active_key="invoice_count",
    after=lambda data, entries: dict(still_out_rental_count=data["still_out_rental_count"]),
    tax_check=_checked_tax,
)


def asset_invoice_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    tax_percent: int = 0,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly invoiced-total trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows, bad tax and unknown filters
    refused; ``limit`` caps the list only."""
    return _report(store, starts_at, ends_at, depot_code, category_code, limit, tax_percent)


asset_invoice_trend = _single_fn(asset_invoice_trend_report, ("tax_percent", 0))


asset_invoice_trend_rows = _rows_fn("total_cents", "asset_invoice_trend_report")
