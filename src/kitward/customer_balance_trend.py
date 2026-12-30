"""Customer balance trend: monthly amount owed per customer over time.

Read-only, half-open window ``[starts_at, ends_at)``: the stock view the
charge trend (billed composition), payment trend (settlement cash) and
deposit trend (custody) each only imply -- what each customer actually
owed at every month end, and whether that debt is growing. Movements
follow the ledger balance exactly: charges on the customer's rentals
add (a negative adjustment charge subtracts), payments and write-offs
subtract, ordinary refunds add back; deposit payments and deposit
refunds (the ledger's ``deposit refund`` marker, matched
case-insensitively) are custody and never move the balance, totalled
beside the window as excluded so the exclusion is visible, not silent.
A charge belongs to its rental's customer in its recorded UTC month; a
settlement belongs whole to its named customer in its recorded month,
even with no rental. Rows before the window set the opening balance,
so closing is opening plus net movement, exact to the cent, and the
final closing is the ledger balance at ``ends_at``. Partly covered
months are ``complete: False``, never scaled up; a negative closing is
customer credit, reported as it stands, never clamped. A customer
filter keeps fleet rank; fleet months and totals cover every customer,
blocked flagged, not hidden. Trend is a least-squares fit of month-end
closing balance (exact fractions, 2dp; direction beyond 5% of mean
absolute closing per month, ``insufficient_data`` under two active
months; momentum compares half averages). Rank by closing, then
charged, then code; ``limit`` caps the list only.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_revenue_trend import (
    _change_percent,
    _percent,
    _rounded,
)
from kitward.customer_balance_trend_cohort import EXCLUDED_KEYS as _EXCLUDED_KEYS
from kitward.customer_balance_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_balance_trend_cohort import aggregates as _aggregates
from kitward.customer_balance_trend_cohort import blank_month as _blank_month
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import money_series_fit as _money_series_fit
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import peak_trough_months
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
    "customer_balance_trend",
    "customer_balance_trend_report",
    "customer_balance_trend_rows",
]


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "customer", ("movement_count",))


def _decorate(months: list[dict[str, Any]], opening: int, scope: list[int] | None) -> None:
    """Opening/closing balance, settlement rate and trailing flow per month."""
    closing = opening
    flows: list[int] = []
    for index, month in enumerate(months):
        flow = int(month["net_movement_cents"])
        flows.append(flow)
        month["opening_cents"] = closing
        settled = int(month["payments_cents"]) + int(month["writeoffs_cents"])
        due = closing + int(month["charged_cents"]) + int(month["refunds_cents"])
        closing += flow
        month.update(
            closing_cents=closing,
            change_percent=None
            if index == 0
            else _change_percent(flow, int(months[index - 1]["closing_cents"])),
            settlement_rate_percent=_percent(settled, due) if due > 0 else None,
            trailing_3m_average_net_movement_cents=_rounded(Fraction(sum(flows[-3:]), 3))
            if len(flows) >= 3
            else None,
        )
        if scope is not None:
            month["share_of_scope_closing_percent"] = _percent(closing, scope[index])


def _trend(months: list[dict[str, Any]]) -> dict[str, Any]:
    """Slope and direction of month-end closing balance."""
    closings = [int(month["closing_cents"]) for month in months]
    count = len(closings)
    active = [month for month in months if month["movement_count"]]
    mean, _mean_absolute, slope, intercept, direction = _money_series_fit(closings, len(active))
    half = count // 2
    first = Fraction(sum(closings[:half]), half) if half else None
    second = Fraction(sum(closings[half:]), count - half)
    momentum = None if first is None else second - first
    peak, trough = peak_trough_months(months, active, "closing_cents")
    return dict(
        active_month_count=len(active),
        direction=direction,
        mean_monthly_closing_cents=_rounded(mean),
        slope_cents_per_month=None if slope is None else _rounded(slope),
        intercept_cents=None if intercept is None else _rounded(intercept),
        first_half_average_closing_cents=None if first is None else _rounded(first),
        second_half_average_closing_cents=_rounded(second),
        momentum_cents=None if momentum is None else _rounded(momentum),
        momentum_percent=_rounded(momentum * 100 / abs(first))
        if momentum is not None and first
        else None,
        peak_month=None if peak is None else peak["month"],
        peak_closing_cents=None if peak is None else int(peak["closing_cents"]),
        trough_month=None if trough is None else trough["month"],
        trough_closing_cents=None if trough is None else int(trough["closing_cents"]),
        months_owed_count=sum(1 for value in closings if value > 0),
        months_in_credit_count=sum(1 for value in closings if value < 0),
    )


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    limit = int(entry["credit_limit_cents"])
    return _money_reasons(
        entry,
        ("balance_growing", "balance_declining", "movement_count", "no_activity"),
        (int(entry["closing_cents"]) < 0, "in_credit"),
        (limit > 0 and int(entry["closing_cents"]) > limit, "over_credit_limit"),
        (bool(entry["blocked"]) and int(entry["closing_cents"]) > 0, "blocked_with_balance"),
        ((entry["share_of_scope_closing_percent"] or 0) > 50, "balance_concentrated"),
        (int(entry["writeoffs_cents"]) > 0, "writeoffs_present"),
        empty_check=(not entry["movement_count"] and not entry["opening_cents"], "no_activity"),
    )


def customer_balance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly balance trend per customer; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown customers refused;
    ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, customer_code, field="customer_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    customers = store.fetch_all(
        "SELECT id, code, name, blocked, credit_limit_cents FROM customers ORDER BY code"
    )
    _require_known_code(
        customers,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
    )
    data = _aggregates(store, start_text, end_text, segments)
    entries: list[dict[str, Any]] = []
    for customer, customer_id, months in _entity_month_rows(
        customers, data, segments, _blank_month, ("rental_count",)
    ):
        entries.append(
            dict(
                **_customer_entry_head(customer),
                months=months,
                opening_cents=int(data["opening"].get(customer_id, 0)),
                credit_limit_cents=int(customer["credit_limit_cents"]),
                rental_count=len(data["customer_rentals"].get(customer_id, set())),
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
        settled = int(entry["payments_cents"]) + int(entry["writeoffs_cents"])
        due = (
            int(entry["opening_cents"]) + int(entry["charged_cents"]) + int(entry["refunds_cents"])
        )
        entry["share_of_scope_closing_percent"] = _percent(
            int(entry["closing_cents"]), scope_closings[-1]
        )
        entry["settlement_rate_percent"] = _percent(settled, due) if due > 0 else None
        entry["credit_headroom_cents"] = (
            int(entry["credit_limit_cents"]) - int(entry["closing_cents"])
            if int(entry["credit_limit_cents"]) > 0
            else None
        )
        entry["reasons"] = _reasons(entry)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["closing_cents"]), -int(e["charged_cents"]), str(e["customer_code"])),
    )
    totals = dict(
        **_totals_head(
            "customer",
            entries,
            segments,
            "movement_count",
            middle=dict(opening_cents=fleet_opening, closing_cents=scope_closings[-1]),
        ),
        customers_owed_count=sum(1 for e in entries if int(e["closing_cents"]) > 0),
        customers_in_credit_count=sum(1 for e in entries if int(e["closing_cents"]) < 0),
        over_credit_limit_count=sum(
            1
            for e in entries
            if int(e["credit_limit_cents"]) > 0
            and int(e["closing_cents"]) > int(e["credit_limit_cents"])
        ),
        **_totals_sums(fleet_months, _SUM_KEYS, window=data["window"]),
        **{key: data["excluded"][key] for key in _EXCLUDED_KEYS},
        direction_counts=_money_direction_counts(entries),
    )
    return _trend_report(
        ranked, "customer", win, fleet_months, totals, head=dict(customer_code=wanted)
    )


customer_balance_trend = _scoped_single_fn(
    customer_balance_trend_report, "customer", "customer_code"
)


customer_balance_trend_rows = _scoped_money_rows_fn(
    "customer", "closing_cents", "customer_balance_trend_report"
)
