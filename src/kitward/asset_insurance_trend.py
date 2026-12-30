"""Asset insurance trend: monthly cover and premium per asset.

Read-only over ``[starts_at, ends_at)``. Distinct from the policy
register (one exact list) and the expiry horizon: this follows
each asset's insurance month by month. Premium and excess are a
starting cohort — a policy's money lands whole in its UTC start
month, never apportioned across the cover it buys, because the
register records what was paid, not an accrual. Cover itself is
measured exactly: ``covered_seconds`` is the policy window's
intersection with each month segment, and ``gap_seconds`` is the
rest of that segment, so an uninsured month and a half-covered
month read differently. A policy that started before the window
contributes cover (and an expiry, if it ends inside) but no
premium here; one starting at the window end contributes
nothing. Expiries cohort by UTC end month.

Depot and category are current register values and may filter
scope; every asset in scope appears, retired/lost included,
zero-filled. Months are zero-filled, partial months
``complete: False``, never scaled. The trend is a least-squares
fit of monthly premium cents; direction compares slope with
mean absolute premium (beyond 5%/month ``growing``/
``declining``, else ``stable``), under two starting months
``insufficient_data``. Rows rank by premium cents, policy
count, code; ``limit`` caps the list only.

Unreadable policy markers are counted beside the totals, never
listed as money or cover; the count is fleet-wide, not
window-filtered, because an unreadable marker has no
trustworthy window. Money and cover reconcile exactly: scope
plus out-of-scope equals every policy touching the window.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_insurance_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_insurance_trend_cohort import aggregates as _aggregates
from kitward.asset_insurance_trend_cohort import blank_month as _blank_month
from kitward.asset_insurance_trend_reading import decorate as _decorate
from kitward.asset_insurance_trend_reading import rates as _rates
from kitward.asset_insurance_trend_reading import reasons as _reasons
from kitward.asset_insurance_trend_reading import segment_seconds as _segment_seconds
from kitward.asset_insurance_trend_reading import trend as _trend
from kitward.store import Store
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import finish_money_asset_report as _finish_money
from kitward.trend_support import percent as _percent

Instant = datetime | str

__all__ = [
    "_DIRECTIONS",
    "_SUM_KEYS",
    "Instant",
    "_aggregates",
    "_blank_month",
    "_decorate",
    "_rates",
    "_segment_seconds",
    "_trend",
    "asset_insurance_trend",
    "asset_insurance_trend_report",
    "asset_insurance_trend_rows",
]

_scaffold = _scaffold_fn(
    "daily_rate_cents", _aggregates, _blank_month, _SUM_KEYS, "policy_count",
    lambda data, _asset, code, months: (dict(
        insurer_count=sum(int(m["insurer_count"]) for m in months),
        covered_at_window_end=code in data["covered_at_end"]), {}),
    moment_fn=_checked_moment, key_field="code", extra_sum_keys=("insurer_count",),
    rental_counts_key=None, unattributed_key=None,
    datetime_code_aggregates=True)  # fmt: skip


def asset_insurance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly insurance trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    scope, data, entries, fleet_months = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit
    )
    segments = scope.segments
    for index, fleet in enumerate(fleet_months):
        fleet["covered_asset_count"] = sum(
            1 for e in entries if e["months"][index]["covered_seconds"]
        )
    scope_premium = [int(fleet["premium_cents"]) for fleet in fleet_months]
    grand_premium = sum(scope_premium)
    for entry in entries:
        _decorate(entry["months"], segments, scope_premium)
        entry["gap_seconds"] = sum(int(m["gap_seconds"]) for m in entry["months"])
        entry.update(_trend(entry["months"]), **_rates(entry))
        entry["share_of_scope_premium_percent"] = _percent(
            int(entry["premium_cents"]), grand_premium
        )
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, segments, None)
    # Fleet gap is per-asset gaps summed, not one asset's segment.
    for index, fleet in enumerate(fleet_months):
        fleet["gap_seconds"] = sum(int(e["months"][index]["gap_seconds"]) for e in entries)
        fleet.update(_rates(fleet))
    return _finish_money(
        scope,
        entries,
        fleet_months,
        _SUM_KEYS,
        rank_keys=("premium_cents", "policy_count"),
        active_key="policy_count",
        directions=_DIRECTIONS,
        totals_hook=lambda totals: totals.update(_rates(totals)),
        before=dict(
            covered_asset_count=sum(1 for entry in entries if entry["covered_seconds"]),
            gap_seconds=sum(int(entry["gap_seconds"]) for entry in entries),
        ),
        after=dict(unreadable_records=data["unreadable_records"]),
        outside=data["outside"],
        window=data["window"],
        unattributed=False,
    )


asset_insurance_trend = _single_fn(asset_insurance_trend_report)


asset_insurance_trend_rows = _rows_fn("premium_cents", "asset_insurance_trend_report")
