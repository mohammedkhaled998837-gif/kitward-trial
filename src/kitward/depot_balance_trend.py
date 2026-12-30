"""Depot balance trend: monthly outstanding balance per depot.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the charge trend (billed), payment trend (cash) and deposit trend
(custody): what is still owed against hires homed at each depot.
The balance follows the ledger exactly: charges add, payments and
write-offs subtract, ordinary refunds add back, and deposit custody
(``deposit`` rows and deposit refunds, marker matched
case-insensitively) never moves it; excluded custody is totalled
beside, never netted. Events before the window fold into an opening
balance, so each month carries its start and end balance;
impossible orderings from direct writes move the arithmetic, never
clamped, so a negative closing stands.

Charges belong to their creation month, settlements to their
recorded month; both split evenly across their rental's lines, the
sign-carrying remainder to the first line by depot then asset code,
and each line's share lands at the depot the asset is homed at, so
a cross-depot hire moves both depots. Settlements with no rental or
no lines, and charges on line-less rentals, are unattributed, never
guessed. Depot/category are current register values; a category
filter narrows scope to lines in that category, a depot filter
lists only that depot at fleet rank. Every depot appears, inactive
included. Months are zero-filled; a partly covered month is
``complete: False``, never scaled, and a silent month carries the
balance forward. The trend fits month-end closing balances by least
squares (exact fractions; beyond 5% of mean absolute closing per
month is ``growing``/``declining``, else ``stable``; under two
active months ``insufficient_data``), momentum compares halves.
Rows rank by closing balance, charges, code; ``limit`` caps the
list only. Scope + unattributed + out-of-scope reconciles to every
balance event, opening and closing alike.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_balance_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import _require_filter
from kitward.depot_balance_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import finish_balance_entries as _finish_balance_entries
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "Instant",
    "depot_balance_trend",
    "depot_balance_trend_report",
    "depot_balance_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "depot", ("event_count",))


_reasons = _reasons_fn(
    ("balance_growing", "balance_declining", "event_count", "no_balance_activity"),
    lambda e: (int(e["closing_balance_cents"]) > 0, "outstanding_balance"),
    lambda e: (int(e["closing_balance_cents"]) < 0, "in_credit"),
    lambda e: (int(e["closing_balance_cents"]) == 0 and bool(e["event_count"]), "settled_in_full"),
    lambda e: (bool(e["writeoffs_cents"]), "writeoffs_present"),
    lambda e: (not e["active"] and bool(e["event_count"]), "inactive_depot_balance"),
)


def depot_balance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly outstanding-balance trend per depot; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, depot_code, field="depot_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "asset_count")
    _require_known_code(
        depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, category)
    entries: list[dict[str, Any]] = []
    for depot, depot_id, months in _entity_month_rows(
        depots, data, segments, _blank_month, ("asset_count",)
    ):
        opening = int(data["opening"].get(depot_id, 0))
        entries.append(
            dict(
                **_depot_entry_head(depot),
                registered_asset_count=int(depot["asset_count"]),
                months=months,
                rental_count=len(data["depot_rentals"].get(depot_id, set())),
                balance_asset_count=len(data["depot_assets"].get(depot_id, set())),
                opening_balance_cents=opening,
                **_month_sums(months, _SUM_KEYS),
            )
        )

    # Distinct rentals with a balance event in scope, not incidences.
    fleet_months = _fleet_months(entries, data, segments)
    scope_opening, total_closing = _finish_balance_entries(
        entries, fleet_months, _decorate, _trend, _reasons
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["closing_balance_cents"]), -int(e["charges_cents"]), e["depot_code"]),
    )
    outside, window, excluded = data["outside"], data["window"], data["excluded"]
    totals = dict(
        **_totals_head("depot", entries, segments, "event_count"),
        opening_balance_cents=scope_opening,
        closing_balance_cents=total_closing,
        unattributed_opening_balance_cents=data["unattributed_opening"],
        out_of_scope_opening_balance_cents=data["outside_opening"],
        window_opening_balance_cents=data["window_opening"],
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        window_rental_count=data["window_rental_count"],
        window_excluded_deposit_cents=excluded["deposit_cents"],
        window_excluded_deposit_refund_cents=excluded["deposit_refund_cents"],
        window_excluded_custody_count=excluded["custody_count"],
        direction_counts=_money_direction_counts(entries),
    )
    for prefix in ("unattributed_", "out_of_scope_", "window_"):
        totals[f"{prefix}closing_balance_cents"] = (
            totals[f"{prefix}opening_balance_cents"] + totals[f"{prefix}net_change_cents"]
        )
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=wanted, category_code=category),
    )


depot_balance_trend = _scoped_single_fn(depot_balance_trend_report, "depot", "depot_code")


depot_balance_trend_rows = _scoped_money_rows_fn(
    "depot", "net_change_cents", "depot_balance_trend_report"
)
