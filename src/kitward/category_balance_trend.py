"""Category balance trend: monthly outstanding balance per category.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from
the charge trend (billed), payment trend (cash) and deposit trend
(custody): what is still owed against each category's hires. The
balance follows the ledger exactly: charges add, payments and
write-offs subtract, ordinary refunds add back, and deposit custody
(``deposit`` rows and deposit refunds, marker matched
case-insensitively) never moves it; excluded custody is totalled
beside, never netted. Events before the window fold into an opening
balance, so each month carries its start and end balance;
impossible orderings from direct writes move the arithmetic, never
clamped, so a negative closing stands.

Charges belong to their creation month, settlements to their
recorded month; both split evenly across their rental's lines, the
sign-carrying remainder to the first line by depot then asset code;
each line's share lands in the asset's category, so a mixed hire
owes in both categories. Settlements with no rental or no lines,
and charges on line-less rentals, are unattributed, never guessed.
Category/depot are current register values; a depot filter narrows
scope to lines homed there, a category filter lists only that
category at fleet rank. Every category appears, empty included.

Months are zero-filled; a partly covered month is ``complete:
False``, never scaled, and a silent month carries the balance
forward. The trend fits month-end closing balances by least
squares (exact fractions; beyond 5% of mean absolute closing per
month is ``growing``/``declining``, else ``stable``; under two
active months ``insufficient_data``), momentum compares halves.
Rows rank by closing balance, charges, code; ``limit`` caps the
list only. Scope + unattributed + out-of-scope reconciles to every
balance event. Scope counts are line incidences.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_balance_trend import (
    _SUM_KEYS,
    _decorate,
    _trend,
)
from kitward.asset_charge_trend import _checked_moment
from kitward.category_balance_trend_cohort import aggregates as _aggregates
from kitward.category_balance_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import finish_balance_entries as _finish_balance_entries
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.trend_support import require_filter as _require_filter

Instant = datetime | str

_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "category", ("event_count",))

__all__ = [
    "Instant",
    "category_balance_trend",
    "category_balance_trend_report",
    "category_balance_trend_rows",
]


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    closing = int(entry["closing_balance_cents"])
    return _money_reasons(
        entry,
        ("balance_growing", "balance_declining", "event_count", "no_balance_activity"),
        (closing > 0, "outstanding_balance"),
        (closing < 0, "in_credit"),
        (closing == 0 and bool(entry["event_count"]), "settled_in_full"),
        (bool(entry["writeoffs_cents"]), "writeoffs_present"),
        (bool(entry["retired_asset_balance"]), "balance_after_retirement"),
        (not entry["registered_asset_count"], "empty_category"),
    )


def category_balance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly outstanding-balance trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    _start, _end, checked_limit, wanted, start_text, end_text, segments = _report_window(
        starts_at, ends_at, limit, category_code, field="category_code", moment_fn=_checked_moment
    )
    depot = _require_filter(store, depot_code, field="depot")
    categories = _category_register(store)
    _require_known_code(
        categories, wanted, message=f"category {wanted!r} does not exist", code="category_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, depot)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = [
            dict(monthly.get((category_id, str(s["month"]))) or _blank_month(s)) for s in segments
        ]
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_balance=category_id in data["retired_balance"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                balance_asset_count=len(data["category_assets"].get(category_id, set())),
                opening_balance_cents=int(data["opening"].get(category_id, 0)),
                **_month_sums(months, _SUM_KEYS),
            )
        )
    fleet_months = _fleet_months(entries, data, segments)
    scope_opening, total_closing = _finish_balance_entries(
        entries, fleet_months, _decorate, _trend, _reasons
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["closing_balance_cents"]),
            -int(e["charges_cents"]),
            e["category_code"],
        ),
    )
    outside, window, excluded = data["outside"], data["window"], data["excluded"]
    totals = dict(
        **_totals_head(
            "category", entries, segments, "event_count", ranked=ranked, top_key="event_count"
        ),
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
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=wanted, depot_code=depot),
        entries_key="categories",
    )


category_balance_trend = _scoped_single_fn(
    category_balance_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_balance_trend_rows = _scoped_money_rows_fn(
    "category", "net_change_cents", "category_balance_trend_report", entries_key="categories"
)
