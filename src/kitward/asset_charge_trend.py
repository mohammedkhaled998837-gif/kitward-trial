"""Asset charge trend: monthly charge composition per asset over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
revenue trend (net billed) and payment trend (cash): this reads *what
charges are made of* -- rental hire money against extras (late, damage,
cleaning, delivery, other, net of credits in those kinds), how often
charges land, and whether the extras burden is rising. A charge belongs
to its UTC creation month, split evenly across its rental's lines, the
sign-carrying remainder to the first line by depot then asset code.
Positive shares are gross, negative credits; a zero share still counts
as an incidence. Line-less charges are unattributed, never guessed.
Depot/category are current register values and may filter the scope;
every asset in scope appears, retired/lost included.

Months are zero-filled; a partly covered month is ``complete: False``,
never scaled. The trend is a least-squares fit of monthly extras, exact
fractions at two decimals; direction compares slope with mean absolute
extras (beyond 5%/month ``growing``/``declining``, else ``stable``),
fewer than two charged months is ``insufficient_data``, momentum
compares halves. Rows rank by extras, net, code; ``limit`` caps the
list only. Money reconciles exactly: scope + unattributed +
out-of-scope equals every window charge. Scope charge counts are asset
incidences; the window count is charge rows.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend_cohort import (
    KINDS as _KINDS,
)
from kitward.asset_charge_trend_cohort import (
    SUM_KEYS as _SUM_KEYS,
)
from kitward.asset_charge_trend_cohort import (
    add_share as _add_share,
)
from kitward.asset_charge_trend_cohort import (
    aggregates as _aggregates,
)
from kitward.asset_charge_trend_cohort import (
    blank_month as _blank_month,
)
from kitward.asset_charge_trend_reading import checked_moment as _checked_moment
from kitward.asset_charge_trend_reading import decorate as _decorate
from kitward.asset_charge_trend_reading import reasons as _reasons
from kitward.asset_charge_trend_reading import trend as _trend
from kitward.store import Store
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import derived_money_report_fn as _report_fn
from kitward.trend_support import month_sums as _entry_sums
from kitward.trend_support import trend_extra_fn as _extra_fn

Instant = datetime | str

__all__ = [
    "_DIRECTIONS",
    "_KINDS",
    "_SUM_KEYS",
    "Instant",
    "_add_share",
    "_blank_month",
    "_checked_moment",
    "_decorate",
    "_trend",
    "asset_charge_trend",
    "asset_charge_trend_report",
    "asset_charge_trend_rows",
]


_scaffold = _scaffold_fn(
    "replacement_cents", _aggregates, _blank_month, _SUM_KEYS, "charge_count",
    _extra_fn(kinds=_KINDS, kind_cents_from=1, kind_counts=True),
    moment_fn=_checked_moment)  # fmt: skip

_report = _report_fn(
    _scaffold,
    _SUM_KEYS,
    "extras_cents",
    (_decorate, _trend, _reasons),
    (
        ("share_of_scope_extras_percent", "%", "extras_cents", None),
        ("credit_rate_percent", "%", "credits_cents", "gross_charges_cents"),
        ("extras_share_of_net_percent", "%", "extras_cents", "net_charges_cents"),
        ("rental_share_of_net_percent", "%", "rental_cents", "net_charges_cents"),
        ("net_per_rental_cents", "/", "net_charges_cents", "rental_count"),
        ("extras_per_rental_cents", "/", "extras_cents", "rental_count"),
        ("net_per_charge_cents", "/", "net_charges_cents", "charge_count"),
        ("charges_per_rental", "/", "charge_count", "rental_count"),
    ),
    rank_keys=("extras_cents", "net_charges_cents"),
    active_key="charge_count",
    after=lambda data, entries: {
        **_entry_sums(entries, [f"{kind}_cents" for kind in _KINDS[1:]]),
        **_entry_sums(entries, [f"{kind}_charge_count" for kind in _KINDS]),
        "window_rental_count": data["window_rental_count"],
    },
)


def asset_charge_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly charge-composition trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters refused;
    ``limit`` caps the list only."""

    # Rental count is distinct rentals charged, not asset incidences.
    return _report(store, starts_at, ends_at, depot_code, category_code, limit)


asset_charge_trend = _single_fn(asset_charge_trend_report)


asset_charge_trend_rows = _rows_fn("extras_cents", "asset_charge_trend_report")
