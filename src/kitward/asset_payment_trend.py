"""Asset payment trend: monthly cash collected per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. A settlement row
belongs to the UTC month it was created in and is split evenly across its
rental's lines, the sign-carrying remainder to the first line by depot then
asset code, matching the revenue breakdown. This is cash, not billed
revenue: ``payment`` rows add, ordinary ``refund`` rows subtract, and the
difference is net cash. Write-offs settle a balance without cash moving, so
they sit beside net cash and are never added to it. Deposit custody is not
income either: ``deposit`` rows and deposit refunds (the ledger's
``deposit refund`` note marker, matched exactly as the balance does) are
reported beside, in and out, never netted into collections. Settlements
with no rental, or on a rental with no lines, are unattributed, never
guessed onto an asset. Depot/category are current register values and may
filter the scope; every asset in scope appears, retired/lost included,
since cash collected against their hires is real.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real zeros.
Each month carries a trailing three-month average of net cash (``None``
until three months exist) and the refund rate. The trend is a
least-squares fit of monthly net cash, exact fractions at two decimals;
direction compares slope with mean absolute net cash (beyond 5% of that
scale per month is ``growing``/``declining``, inside it ``stable``), fewer
than two months with a cash settlement is ``insufficient_data``, and
momentum compares the second half with the first. Rows rank by net cash,
then payments, then code; ``limit`` caps that list only. Reconciliation is
exact: scope plus unattributed plus out-of-scope (shares outside a filter)
equals every settlement row in the window, for each money column alike.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_payment_trend_cohort import (
    SUM_KEYS as _SUM_KEYS,
)
from kitward.asset_payment_trend_cohort import (
    add_share as _add_share,
)
from kitward.asset_payment_trend_cohort import (
    aggregates as _aggregates,
)
from kitward.asset_payment_trend_cohort import (
    blank_month as _blank_month,
)
from kitward.asset_payment_trend_cohort import (
    signed as _signed,
)
from kitward.asset_payment_trend_reading import (
    decorate as _decorate,
)
from kitward.asset_payment_trend_reading import (
    reasons as _reasons,
)
from kitward.asset_payment_trend_reading import (
    trend as _trend,
)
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
    "_SUM_KEYS",
    "Instant",
    "_add_share",
    "_blank_month",
    "_decorate",
    "_signed",
    "_trend",
    "asset_payment_trend",
    "asset_payment_trend_report",
    "asset_payment_trend_rows",
]


_scaffold = _scaffold_fn(
    "replacement_cents", _aggregates, _blank_month, _SUM_KEYS, "settlement_count",
    _extra_fn(methods=True))  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "net_cash_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_net_cash_percent", "%", "net_cash_cents", None),
        ("refund_rate_percent", "%", "refunds_cents", "payments_cents"),
        ("net_cash_per_rental_cents", "/", "net_cash_cents", "rental_count"),
        ("net_cash_per_settlement_cents", "/", "net_cash_cents", "settlement_count"),
    ),
    rank_keys=("net_cash_cents", "payments_cents"),
    active_key="settlement_count",
    after=lambda data, entries: dict(window_rental_count=data["window_rental_count"]),
)


def asset_payment_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly cash-collected trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters refused;
    ``limit`` caps the list only."""
    # Rental count is distinct rentals settled, not asset incidences.
    return _report(store, starts_at, ends_at, depot_code, category_code, limit)


asset_payment_trend = _single_fn(asset_payment_trend_report)


asset_payment_trend_rows = _rows_fn("net_cash_cents", "asset_payment_trend_report")
