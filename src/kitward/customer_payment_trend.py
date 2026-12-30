"""Customer payment trend: monthly cash collected per customer over time.

Read-only, half-open window ``[starts_at, ends_at)``. A settlement row
belongs to the UTC month it was created in and to the customer named on
the row, whole: unlike the asset view there is nothing to split, and a
settlement with no rental, or on a rental with no lines, still counts
for its customer, never guessed onto anyone else. This is cash, not
billed revenue: ``payment`` rows add, ordinary ``refund`` rows subtract,
and the difference is net cash. Write-offs settle a balance without
cash moving, so they sit beside net cash and are never added to it.
Deposit custody is not income either: ``deposit`` rows and deposit
refunds (the ledger's ``deposit refund`` note marker, matched exactly
as the balance does) are reported beside, in and out, never netted
into collections. Every registered customer appears, blocked included,
since cash collected from them is real; blocked is flagged, not hidden.

A depot/category filter narrows the scope to settlements whose rental's
first line (depot code, then asset code) is homed there or in that
category, on current register values; settlements outside it, and
settlements with no rental or no lines, total as out-of-scope beside
the scope, so scope plus out-of-scope equals every settlement row in
the window, for each money column alike. A customer filter lists only
that customer at their fleet rank; fleet months and totals always
cover the whole scope.

Months are zero-filled UTC calendar months; a partly covered month is
``complete: False``, never scaled up, and silent months are real
zeros. Each month carries a trailing three-month average of net cash
(``None`` until three months exist) and the refund rate. The trend is
a least-squares fit of monthly net cash, exact fractions at two
decimals; direction compares slope with mean absolute net cash (beyond
5% of that scale per month is ``growing``/``declining``, inside it
``stable``), fewer than two months with a cash settlement is
``insufficient_data``, and momentum compares the second half with the
first. Rows rank by net cash, then payments, then code; ``limit`` caps
that list only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_payment_trend import _SUM_KEYS, _decorate, _trend
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.customer_payment_trend_cohort import aggregates as _aggregates
from kitward.customer_payment_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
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


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "customer", ("settlement_count",))


_reasons = _reasons_fn(
    (None, "declining_cash", "settlement_count", "no_cash_collected"),
    lambda e: (
        int(e["payments_cents"]) > 0 and int(e["refunds_cents"]) * 10 > int(e["payments_cents"]),
        "refunds_heavy",
    ),
    lambda e: (bool(e["writeoff_cents"]), "writeoffs_present"),
    lambda e: (bool(e["blocked"]), "blocked_customer"),
)


def customer_payment_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly cash-collected trend per customer; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    win = _report_window(starts_at, ends_at, limit, customer_code, field="customer_code")
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    customers = store.fetch_all(
        """
        SELECT id, code, name, blocked, credit_limit_cents
        FROM customers ORDER BY code
        """
    )
    _require_known_code(
        customers,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
    )
    data = _aggregates(store, start_text, end_text, segments, depot, category)
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month
    ):
        by_method = data["methods"].get(customer_id, {})
        entries.append(
            dict(
                **_customer_entry_head(customer),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                months=months,
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
                methods=dict(sorted(by_method.items())),
                **_month_sums(months, _SUM_KEYS),
            )
        )

    # Distinct rentals settled in scope, not customer incidences.
    fleet_months = _fleet_months(entries, data, segments)
    scope_nets = [int(fleet["net_cash_cents"]) for fleet in fleet_months]
    total_net = sum(scope_nets)
    for entry in entries:
        _decorate(entry["months"], scope_nets)
        entry.update(_trend(entry["months"]))
        payments, net = int(entry["payments_cents"]), int(entry["net_cash_cents"])
        entry["share_of_scope_net_cash_percent"] = _percent(net, total_net)
        entry["refund_rate_percent"] = _percent(int(entry["refunds_cents"]), payments)
        rentals = int(entry["rental_count"])
        settlements = int(entry["settlement_count"])
        entry["net_cash_per_rental_cents"] = _per_unit(net, rentals)
        entry["net_cash_per_settlement_cents"] = _per_unit(net, settlements)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (
            -int(e["net_cash_cents"]),
            -int(e["payments_cents"]),
            str(e["customer_code"]),
        ),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head("customer", entries, segments, "settlement_count"),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _trend_report(
        ranked,
        "customer",
        win,
        fleet_months,
        totals,
        head=dict(customer_code=wanted, depot_code=depot, category_code=category),
    )


customer_payment_trend = _scoped_single_fn(
    customer_payment_trend_report, "customer", "customer_code"
)


customer_payment_trend_rows = _scoped_money_rows_fn(
    "customer", "net_cash_cents", "customer_payment_trend_report"
)
