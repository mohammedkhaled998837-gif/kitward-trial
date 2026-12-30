"""Asset balance trend: monthly outstanding balance per asset.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
charge trend (billed), payment trend (cash) and deposit trend
(custody): what is still owed against each asset's hires. The balance
follows the ledger exactly: charges add, payments and write-offs
subtract, ordinary refunds add back, and deposit custody (``deposit``
rows and deposit refunds, marker matched case-insensitively) never
moves it; excluded custody is totalled beside, never netted. Events
before the window fold into an opening balance, so each month carries
its start and end balance; impossible orderings from direct writes
move the arithmetic, never clamped, so a negative closing stands.

Charges belong to their creation month, settlements to their recorded
month; both split evenly across their rental's lines, the
sign-carrying remainder to the first line by depot then asset code.
Settlements with no rental or no lines, and charges on line-less
rentals, are unattributed, never guessed. Depot/category are current
register values and may filter scope; every asset in scope appears,
retired/lost included. Months are zero-filled; a partly covered month
is ``complete: False``, never scaled, and a silent month carries the
balance forward. The trend fits month-end closing balances by least
squares (exact fractions; beyond 5% of mean absolute closing per
month is ``growing``/``declining``, else ``stable``; under two active
months ``insufficient_data``), momentum compares halves. Rows rank by
closing balance, charges, code; ``limit`` caps the list only. Scope +
unattributed + out-of-scope reconciles to every balance event.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_balance_trend_cohort import SIGNS as _SIGNS
from kitward.asset_balance_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.asset_balance_trend_cohort import add as _add
from kitward.asset_balance_trend_cohort import aggregates as _aggregates
from kitward.asset_balance_trend_cohort import blank_month as _blank_month
from kitward.asset_balance_trend_cohort import settlement_column as _settlement_column
from kitward.asset_balance_trend_reading import decorate as _decorate
from kitward.asset_balance_trend_reading import reasons as _reasons
from kitward.asset_balance_trend_reading import trend as _trend
from kitward.asset_charge_trend import _checked_moment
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
    "_SIGNS",
    "_SUM_KEYS",
    "Instant",
    "_add",
    "_blank_month",
    "_decorate",
    "_settlement_column",
    "_trend",
    "asset_balance_trend",
    "asset_balance_trend_report",
    "asset_balance_trend_rows",
]


_scaffold = _scaffold_fn(
    "daily_rate_cents", _aggregates, _blank_month, _SUM_KEYS, "event_count",
    _extra_fn(opening_key="opening_balance_cents"), moment_fn=_checked_moment)  # fmt: skip


def asset_balance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly outstanding-balance trend per asset; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    # Rental count is distinct rentals with a balance event, not incidences.
    scope, data, entries, fleet_months = _scaffold(
        store, starts_at, ends_at, depot_code, category_code, limit)  # fmt: skip
    scope_opening = sum(int(e["opening_balance_cents"]) for e in entries)
    # Fleet closing balances first: each asset's share is read off them.
    _decorate(fleet_months, scope_opening, None)
    scope_closing = [int(fleet["closing_balance_cents"]) for fleet in fleet_months]
    total_closing = scope_closing[-1] if scope_closing else scope_opening
    for entry in entries:
        _decorate(entry["months"], int(entry["opening_balance_cents"]), scope_closing)
        entry.update(_trend(entry["months"]))
        closing = int(entry["opening_balance_cents"]) + int(entry["net_change_cents"])
        entry["closing_balance_cents"] = closing
        entry["share_of_scope_closing_balance_percent"] = _percent(closing, total_closing)
        settled = int(entry["payments_cents"]) + int(entry["writeoffs_cents"])
        entry["settlement_rate_percent"] = _percent(
            settled - int(entry["refunds_cents"]), int(entry["charges_cents"])
        )
        rentals = int(entry["rental_count"])
        entry["closing_balance_per_rental_cents"] = _per_count(closing, rentals)
        entry["reasons"] = _reasons(entry)
    excluded = data["excluded"]

    def closing_totals(totals: dict[str, Any]) -> None:
        for prefix in ("unattributed_", "out_of_scope_", "window_"):
            totals[f"{prefix}closing_balance_cents"] = (
                totals[f"{prefix}opening_balance_cents"] + totals[f"{prefix}net_change_cents"]
            )

    return _finish_money(
        scope,
        entries,
        fleet_months,
        _SUM_KEYS,
        rank_keys=("closing_balance_cents", "charges_cents"),
        active_key="event_count",
        directions=_DIRECTIONS,
        totals_hook=closing_totals,
        before=dict(
            opening_balance_cents=scope_opening,
            closing_balance_cents=total_closing,
            unattributed_opening_balance_cents=data["unattributed_opening"],
            out_of_scope_opening_balance_cents=data["outside_opening"],
            window_opening_balance_cents=data["window_opening"],
        ),
        after=dict(
            window_rental_count=data["window_rental_count"],
            window_excluded_deposit_cents=excluded["deposit_cents"],
            window_excluded_deposit_refund_cents=excluded["deposit_refund_cents"],
            window_excluded_custody_count=excluded["custody_count"],
        ),
        outside=data["outside"],
        window=data["window"],
    )


asset_balance_trend = _single_fn(asset_balance_trend_report)


asset_balance_trend_rows = _rows_fn("net_change_cents", "asset_balance_trend_report")
