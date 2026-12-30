"""Customer deposit trend: monthly custody held per customer over time.

Read-only, half-open window ``[starts_at, ends_at)``: how much of each customer's
deposit money was taken, handed back, and still held at each month end -- the custody
view the payment trend only reports beside cash and deposit aging only snapshots.
Custody rows are ``deposit`` payments (taken) and ``refund`` payments carrying the
ledger's ``deposit refund`` marker, matched case-insensitively exactly as the balance
matches it (refunded); ordinary payments/refunds and write-offs never move custody.
A row belongs whole to its named customer in its recorded UTC month, even with no
rental or no lines. Rows before the window set opening custody, so closing is opening
plus taken less refunded, exact to the cent; partly covered months are
``complete: False``, never scaled up, and negative closing custody is reported as it
stands, never clamped. A depot/category filter scopes to rows whose rental's first
line (depot, then asset code) is homed there/in that category, on current register
values; outside rows total beside the scope for opening and window alike, so scope
plus out-of-scope equals every custody row before ``ends_at``. A customer filter
keeps fleet rank; fleet months/totals cover the whole scope; every customer appears,
blocked flagged, not hidden. Beside the flow, each entry carries stock at
``ends_at``: rentals checked out before then with a deposit held, remaining judged
with refunds recorded before ``ends_at``, split awaiting refund (returned before
``ends_at``) vs still out; flow closing vs stock remaining difference is reported,
never adjusted. Trend is a least-squares fit of month-end closing custody (exact
fractions, 2dp; direction beyond 5% of mean absolute closing per month,
``insufficient_data`` under two event months; momentum compares half averages).
Rank by closing, then taken, then code; ``limit`` caps the list only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
    _rounded,
)
from kitward.customer_deposit_trend_cohort import STOCK_KEYS as _STOCK_KEYS
from kitward.customer_deposit_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_deposit_trend_cohort import aggregates as _aggregates
from kitward.customer_deposit_trend_cohort import blank_month as _blank_month
from kitward.customer_deposit_trend_reading import decorate as _decorate
from kitward.customer_deposit_trend_reading import reasons as _reasons
from kitward.customer_deposit_trend_reading import trend as _trend
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_deposit_trend",
    "customer_deposit_trend_report",
    "customer_deposit_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(
    _blank_month, _SUM_KEYS, "customer", ("custody_event_count",)
)


def customer_deposit_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly deposit custody trend per customer; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, customer_code, field="customer_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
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
        opening = int(data["opening"].get(customer_id, 0))
        stock = data["stock"].get(
            customer_id,
            {**dict.fromkeys(_STOCK_KEYS, 0), "oldest_awaiting_returned_at": None},
        )
        entries.append(
            dict(
                **_customer_entry_head(customer),
                months=months,
                opening_cents=opening,
                credit_limit_cents=int(customer["credit_limit_cents"]),
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
                **stock,
                **_month_sums(months, _SUM_KEYS),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    fleet_opening = sum(int(e["opening_cents"]) for e in entries)
    _decorate(fleet_months, fleet_opening, None)
    scope_closings = [int(fleet["closing_cents"]) for fleet in fleet_months]
    for entry in entries:
        _decorate(entry["months"], int(entry["opening_cents"]), scope_closings)
        entry["closing_cents"] = int(entry["months"][-1]["closing_cents"])
        entry.update(_trend(entry["months"]))
        taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
        entry["share_of_scope_closing_percent"] = _percent(
            int(entry["closing_cents"]), scope_closings[-1]
        )
        entry["refund_rate_percent"] = _percent(refunded, taken)
        entry["return_rate_percent"] = _percent(refunded, int(entry["opening_cents"]) + taken)
        entry["average_taken_cents"] = (
            _rounded(Fraction(taken, int(entry["taken_count"]))) if entry["taken_count"] else None
        )
        entry["average_refund_cents"] = (
            _rounded(Fraction(refunded, int(entry["refund_count"])))
            if entry["refund_count"]
            else None
        )
        stock_remaining = int(entry["awaiting_refund_cents"]) + int(entry["still_out_cents"])
        entry["stock_remaining_cents"] = stock_remaining
        entry["custody_difference_cents"] = int(entry["closing_cents"]) - stock_remaining
        entry["reasons"] = _reasons(entry)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["closing_cents"]), -int(e["taken_cents"]), str(e["customer_code"])),
    )
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "customer",
            entries,
            segments,
            "custody_event_count",
            middle=dict(opening_cents=fleet_opening),
        ),
        closing_cents=scope_closings[-1],
        all_opening_cents=data["opening_all"],
        out_of_scope_opening_cents=data["opening_outside"],
        out_of_scope_closing_cents=data["opening_outside"] + int(outside["net_flow_cents"]),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        **_month_sums(entries, _STOCK_KEYS),
        stock_remaining_cents=sum(int(e["stock_remaining_cents"]) for e in entries),
        custody_difference_cents=sum(int(e["custody_difference_cents"]) for e in entries),
        direction_counts=_money_direction_counts(entries),
    )
    return _trend_report(
        ranked,
        "customer",
        win,
        fleet_months,
        totals,
        head=dict(customer_code=wanted, depot_code=depot, category_code=category),
    )


customer_deposit_trend = _scoped_single_fn(
    customer_deposit_trend_report, "customer", "customer_code"
)


customer_deposit_trend_rows = _scoped_money_rows_fn(
    "customer", "closing_cents", "customer_deposit_trend_report"
)
