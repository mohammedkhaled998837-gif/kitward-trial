"""Category payment trend: monthly cash collected per category.

Read-only, half-open window ``[starts_at, ends_at)``. A settlement row
belongs to the UTC month it was created in and is split evenly across
its rental's lines, the sign-carrying remainder to the first line by
depot then asset code (the house rule); a category collects its lines'
shares, so category months sum to the asset payment trend's scope
exactly. This is cash, not billed revenue: ``payment`` rows add,
ordinary ``refund`` rows subtract, and the difference is net cash.
Write-offs settle a balance without cash moving, so they sit beside
net cash and are never added to it. Deposit custody is not income
either: ``deposit`` rows and deposit refunds (the ledger's
``deposit refund`` note marker, matched exactly as the balance does)
are reported beside, in and out, never netted into collections.
Settlements with no rental, or on a rental with no lines, sit on an
``unattributed`` row shown only when one exists, never guessed onto a
category. Category and depot are current register values: a
recategorised asset's past cash follows its present category, and a
depot filter narrows the scope to lines homed there, the shares
outside it totalled beside so scope plus unattributed plus
out-of-scope reconciles to every settlement row in the window, for
each money column alike.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real
zeros. Each month carries a trailing three-month average of net cash
(``None`` until three months exist) and the refund rate. The trend is
a least-squares fit of monthly net cash, exact fractions at two
decimals; direction compares slope with mean absolute net cash
(beyond 5% of that scale per month is ``growing``/``declining``,
inside it ``stable``), fewer than two months with a cash settlement
is ``insufficient_data``, and momentum compares the second half with
the first. Every registered category appears, empty flagged; rows
rank by net cash, then payments, then code; a category filter keeps
the fleet rank and ``limit`` caps the list only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_payment_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import (
    _checked_limit,
    _moment,
    _month_segments,
    _percent,
    _require_filter,
)
from kitward.category_payment_trend_cohort import aggregates as _aggregates
from kitward.errors import NotFoundError
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "category_payment_trend",
    "category_payment_trend_report",
    "category_payment_trend_rows",
]

_UNATTRIBUTED = "unattributed"

_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "category", ("settlement_count",), entry_sum_keys=()
)


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    payments = int(entry["payments_cents"])
    unattributed = entry["category_code"] == _UNATTRIBUTED
    return _money_reasons(
        entry,
        (None, "declining_cash", "settlement_count", "no_cash_collected"),
        (payments > 0 and int(entry["refunds_cents"]) * 10 > payments, "refunds_heavy"),
        (bool(entry["writeoff_cents"]), "writeoffs_present"),
        (not entry["fleet_assets"] and not unattributed, "empty"),
        (not entry["rentable_assets"] and not unattributed, "no_rentable_assets"),
    )


def category_payment_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly cash-collected trend per category; read-only.

    Fractional, naive or offset-less instants and reversed, empty or
    over-ten-year windows are refused. ``category_code`` lists only
    that category at its fleet rank (unknown ``category_not_found``;
    ``unattributed`` names the no-line row when it exists);
    ``depot_code`` narrows the scope to lines homed there (unknown
    ``depot_not_found``). Fleet months and totals always cover every
    category; ``limit`` caps the list only.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    require_window_cap(start, end)
    checked_limit = _checked_limit(limit)
    wanted = None if category_code is None else require_code(category_code, field="category_code")
    depot = _require_filter(store, depot_code, field="depot")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _month_segments(start, end)
    categories = store.fetch_all(
        """
        SELECT c.code, c.name,
               COUNT(a.id) AS fleet_assets,
               COALESCE(SUM(CASE WHEN a.status NOT IN ('retired', 'lost')
                                 THEN 1 ELSE 0 END), 0) AS rentable_assets
        FROM categories c LEFT JOIN assets a ON a.category_id = c.id
        GROUP BY c.id ORDER BY c.code
        """
    )
    data = _aggregates(store, start_text, end_text, segments, depot)
    monthly: dict[tuple[str, str], dict[str, Any]] = data["monthly"]
    if wanted is not None and not (
        any(str(row["code"]) == wanted for row in categories)
        or (wanted == _UNATTRIBUTED and data["has_unattributed"])
    ):
        raise NotFoundError(f"category {wanted!r} does not exist", code="category_not_found")
    roster: list[tuple[str, str, int, int]] = [
        (
            str(row["code"]),
            str(row["name"]),
            int(row["fleet_assets"]),
            int(row["rentable_assets"]),
        )
        for row in categories
    ]
    if data["has_unattributed"]:
        roster.append((_UNATTRIBUTED, "Unattributed", 0, 0))
    entries: list[dict[str, Any]] = []
    for code, name, fleet_assets, rentable in roster:
        if code == _UNATTRIBUTED:
            months = [dict(data["unattributed"][str(s["month"])]) for s in segments]
            # Monthly distinct counts summed: a rental settling in two
            # months counts in each, as the fleet months show it.
            rental_count = sum(int(m["rental_count"]) for m in months)
            customer_count = sum(int(m["customer_count"]) for m in months)
            by_method: dict[str, int] = {}
        else:
            months = [
                dict(monthly.get((code, str(s["month"]))) or _blank_month(s)) for s in segments
            ]
            rental_count = len(data["category_rentals"].get(code, set()))
            customer_count = len(data["category_customers"].get(code, set()))
            by_method = data["methods"].get(code, {})
        entries.append(
            dict(
                category_code=code,
                name=name,
                fleet_assets=fleet_assets,
                rentable_assets=rentable,
                months=months,
                rental_count=rental_count,
                customer_count=customer_count,
                methods=dict(sorted(by_method.items())),
                **_month_sums(months, _SUM_KEYS),
            )
        )
    fleet_months = _fleet_months(
        [e for e in entries if e["category_code"] != _UNATTRIBUTED], data, segments
    )
    scope_nets = [int(fleet["net_cash_cents"]) for fleet in fleet_months]
    total_net = sum(scope_nets)
    for entry in entries:
        _decorate(entry["months"], scope_nets)
        entry.update(_trend(entry["months"]))
        payments, net = int(entry["payments_cents"]), int(entry["net_cash_cents"])
        entry["share_of_scope_net_cash_percent"] = _percent(net, total_net)
        entry["refund_rate_percent"] = _percent(int(entry["refunds_cents"]), payments)
        rentals_count = int(entry["rental_count"])
        settlements = int(entry["settlement_count"])
        rentable = int(entry["rentable_assets"])
        entry["net_cash_per_rental_cents"] = _per_unit(net, rentals_count)
        entry["net_cash_per_settlement_cents"] = _per_unit(net, settlements)
        entry["net_cash_per_rentable_asset_cents"] = _per_unit(net, rentable)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["net_cash_cents"]),
            -int(e["payments_cents"]),
            str(e["category_code"]),
        ),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        category_count=len(categories),
        entry_count=len(entries),
        month_count=len(segments),
        active_category_count=sum(
            1 for e in entries if e["category_code"] != _UNATTRIBUTED and e["settlement_count"]
        ),
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(depot_code=depot),
        entries_key="categories",
    )


category_payment_trend = _scoped_single_fn(
    category_payment_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_payment_trend_rows = _scoped_money_rows_fn(
    "category", "net_cash_cents", "category_payment_trend_report", entries_key="categories"
)
