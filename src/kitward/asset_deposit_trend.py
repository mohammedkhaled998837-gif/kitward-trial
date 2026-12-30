"""Asset deposit trend: monthly deposit custody flow per asset.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the payment
trend (cash, custody beside it) and deposit aging (still held now): a deposit is
taken in the UTC month its rental checked out, at the recorded
``deposit_held_cents``, and leaves in the month a deposit refund was recorded
(the ledger's ``deposit refund`` marker, matched case-insensitively as the
balance does). Ordinary refunds, settlement payments and ``deposit`` rows never
move custody here, so nothing is double-counted. Taken before the window less
refunds recorded before it is the opening balance, so months carry the custody
balance at their end; impossible orderings from direct writes move the
arithmetic, never clamped. Custody is attributed to a rental's lines in
proportion to each line's snapshotted ``deposit_cents`` (remainder cents to the
largest fractional shares, ties by depot then asset code; all-zero snapshots
split evenly, the house rule), and the snapshots total as ``required_cents``
beside what was taken. Line-less rentals and rental-less refunds are
unattributed, never guessed. Depot/category are current register values and
may filter the scope; every asset in scope appears, retired/lost included.
Months are zero-filled, partial months ``complete: False``, never scaled. The
trend fits monthly taken by least squares (exact fractions, two decimals;
beyond 5% of mean absolute taken per month is ``growing``/``declining``, else
``stable``; under two deposit months ``insufficient_data``), momentum compares
halves. Rows rank by taken, closing custody, code; ``limit`` caps the list
only. Scope + unattributed + out-of-scope reconciles to every custody event.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_deposit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_deposit_trend_cohort import add_event as _add_event
from kitward.asset_deposit_trend_cohort import aggregates as _aggregates
from kitward.asset_deposit_trend_cohort import allocate as _allocate
from kitward.asset_deposit_trend_cohort import blank_month as _blank_month
from kitward.asset_deposit_trend_reading import decorate as _decorate
from kitward.asset_deposit_trend_reading import reasons as _reasons
from kitward.asset_deposit_trend_reading import trend as _trend
from kitward.store import Store
from kitward.trend_support import MONEY_DIRECTIONS as _DIRECTIONS
from kitward.trend_support import asset_scaffold_fn as _scaffold_fn
from kitward.trend_support import asset_trend_rows_fn as _rows_fn
from kitward.trend_support import asset_trend_single_fn as _single_fn
from kitward.trend_support import finish_money_asset_report as _finish_money
from kitward.trend_support import per_count as _per_count
from kitward.trend_support import percent as _percent
from kitward.trend_support import trend_extra_fn as _extra_fn

Instant = datetime | str

__all__ = [
    "_DIRECTIONS",
    "_SUM_KEYS",
    "Instant",
    "_add_event",
    "_allocate",
    "_blank_month",
    "_decorate",
    "_trend",
    "asset_deposit_trend",
    "asset_deposit_trend_report",
    "asset_deposit_trend_rows",
]


_scaffold = _scaffold_fn(
    "deposit_cents", _aggregates, _blank_month, _SUM_KEYS, "deposit_checkout_count",
    _extra_fn(opening_key="opening_custody_cents"), moment_fn=_checked_moment,
    entry_key="register_deposit_cents")  # fmt: skip


def asset_deposit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly deposit-custody trend per asset; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters refused;
    ``limit`` caps the list only."""
    # Rental count is distinct rentals with a custody event, not incidences.
    scope, data, entries, fleet_months = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit)  # fmt: skip
    scope_taken = [int(fleet["taken_cents"]) for fleet in fleet_months]
    total_taken = sum(scope_taken)
    scope_opening = sum(int(e["opening_custody_cents"]) for e in entries)
    for entry in entries:
        _decorate(entry["months"], int(entry["opening_custody_cents"]), scope_taken)
        entry.update(_trend(entry["months"]))
        taken, required = int(entry["taken_cents"]), int(entry["required_cents"])
        entry["closing_custody_cents"] = int(entry["opening_custody_cents"]) + int(
            entry["net_custody_cents"]
        )
        entry["share_of_scope_taken_percent"] = _percent(taken, total_taken)
        entry["refund_rate_percent"] = _percent(int(entry["refunded_cents"]), taken)
        entry["coverage_percent"] = _percent(taken, required)
        entry["shortfall_cents"] = required - taken
        checkouts = int(entry["deposit_checkout_count"])
        entry["taken_per_deposit_checkout_cents"] = _per_count(taken, checkouts)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, scope_opening, None)

    def closing_totals(totals: dict[str, Any]) -> None:
        for prefix in ("unattributed_", "out_of_scope_", "window_"):
            totals[f"{prefix}closing_custody_cents"] = (
                totals[f"{prefix}opening_custody_cents"] + totals[f"{prefix}net_custody_cents"]
            )

    return _finish_money(
        scope,
        entries,
        fleet_months,
        _SUM_KEYS,
        rank_keys=("taken_cents", "closing_custody_cents"),
        active_key="deposit_checkout_count",
        directions=_DIRECTIONS,
        totals_hook=closing_totals,
        before=dict(
            opening_custody_cents=scope_opening,
            closing_custody_cents=scope_opening
            + sum(int(f["net_custody_cents"]) for f in fleet_months),
            unattributed_opening_custody_cents=data["unattributed_opening"],
            out_of_scope_opening_custody_cents=data["outside_opening"],
            window_opening_custody_cents=data["window_opening"],
        ),
        after=dict(window_rental_count=data["window_rental_count"]),
        outside=data["outside"],
        window=data["window"],
    )


asset_deposit_trend = _single_fn(asset_deposit_trend_report)


asset_deposit_trend_rows = _rows_fn("taken_cents", "asset_deposit_trend_report")
