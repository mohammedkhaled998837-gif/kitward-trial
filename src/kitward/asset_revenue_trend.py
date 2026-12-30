"""Asset revenue trend: monthly revenue per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. A charge belongs to the UTC month it
was created in and is split evenly across its rental's lines, the sign-carrying remainder
to the first line by depot then asset code, matching the revenue breakdown; positive
shares are gross, negative shares credits. Charges on rentals with no lines are
unattributed, never guessed onto an asset. Deposit custody and payments never appear:
this is billed revenue, not cash and not profit. Depot/category are current register
values and may filter the scope; every asset in scope appears, retired/lost included,
since their historical revenue is real.

Months are zero-filled UTC calendar months; a partly covered month is ``complete: False``,
never scaled up, and silent months are real zeros. Each month carries a trailing
three-month average of net revenue (``None`` until three months exist) and the credit
rate. The trend is a least-squares fit of monthly net revenue, exact fractions at two
decimals; direction compares slope with mean absolute net revenue (beyond 5% of that
scale per month is ``growing``/``declining``, inside it ``stable``), fewer than two active
months is ``insufficient_data``, and momentum compares the second half with the first.
Rows rank by net revenue, then gross, then code; ``limit`` caps that list only.
Reconciliation is exact: scope plus unattributed plus out-of-scope (shares outside a
filter) equals every charge in the window, for gross, credits and net alike.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_revenue_trend_cohort import KINDS as _KINDS
from kitward.asset_revenue_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_revenue_trend_cohort import add_share as _add_share
from kitward.asset_revenue_trend_cohort import aggregates as _aggregates
from kitward.asset_revenue_trend_cohort import blank_month as _blank_month
from kitward.asset_revenue_trend_cohort import split as _split
from kitward.asset_revenue_trend_reading import decorate as _decorate
from kitward.asset_revenue_trend_reading import reasons as _reasons
from kitward.asset_revenue_trend_reading import trend as _trend
from kitward.store import Store
from kitward.trend_support import Instant
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import change_percent as _change_percent
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import derived_money_report_fn as _report_fn
from kitward.trend_support import moment as _moment
from kitward.trend_support import month_segments as _month_segments
from kitward.trend_support import percent as _percent
from kitward.trend_support import require_filter as _require_filter
from kitward.trend_support import rounded as _rounded
from kitward.trend_support import trend_extra_fn as _extra_fn

__all__ = [
    "Instant",
    "_add_share",
    "_blank_month",
    "_change_percent",
    "_checked_limit",
    "_moment",
    "_month_segments",
    "_percent",
    "_require_filter",
    "_rounded",
    "_split",
    "asset_revenue_trend",
    "asset_revenue_trend_report",
    "asset_revenue_trend_rows",
]


_scaffold = _scaffold_fn(
    "replacement_cents", _aggregates, _blank_month, _SUM_KEYS, "charge_count",
    _extra_fn(kinds=_KINDS))  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "net_revenue_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_net_percent", "%", "net_revenue_cents", None),
        ("credit_rate_percent", "%", "credits_cents", "gross_revenue_cents"),
        ("rental_share_percent", "%", "rental_cents", "net_revenue_cents"),
        ("net_per_rental_cents", "/", "net_revenue_cents", "rental_count"),
        ("net_per_charge_cents", "/", "net_revenue_cents", "charge_count"),
    ),
    rank_keys=("net_revenue_cents", "gross_revenue_cents"),
    active_key="charge_count",
    after=lambda data, entries: dict(window_rental_count=data["window_rental_count"]),
)


def asset_revenue_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly revenue trend per asset; read-only. Bad instants, reversed/empty
    or >10-year windows and unknown filters refused; ``limit`` caps the list."""

    # Rental count is distinct rentals billed, not asset incidences.
    return _report(store, starts_at, ends_at, depot_code, category_code, limit)


asset_revenue_trend = _single_fn(asset_revenue_trend_report)


asset_revenue_trend_rows = _rows_fn("net_revenue_cents", "asset_revenue_trend_report")
