"""Customer profitability trend: monthly billed profit over time.

Read-only, half-open window ``[starts_at, ends_at)``; a charge belongs
to the UTC month in which it was created, matching
:func:`kitward.customer_profitability.customer_profitability`, so monthly
figures sum cent-for-cent to that report's window row. Positive charges
are gross billed revenue, negative charges are credits, net is gross
less credits. The mix splits net into core (``rental`` + ``delivery``),
friction (``late`` + ``damage`` + ``cleaning``) and ``other``. Deposit
money is custody and never appears; recorded discounts are already
folded into billed totals, so they are not subtracted again.

Months are zero-filled UTC calendar months intersecting the window; a
partly covered month is flagged ``complete: False`` and never scaled
up to a full month. Silent months are real zeros in every trend
calculation: a customer who stopped hiring is declining, not missing.

The trend line is a least-squares fit of monthly net against month
index, exact fractions presented to two decimals. Direction compares
the slope with mean absolute monthly net: beyond five percent of that
scale per month is ``improving``/``declining``, inside it ``stable``,
and fewer than two active months is ``insufficient_data`` however steep
the line. Momentum compares the second half of the months with the
first, so one spike cannot masquerade as a trend on both measures.
Volatility is the population standard deviation of monthly net, its
coefficient of variation shown only against a positive mean.

Every registered customer appears. Rows rank by total net, then gross,
then code; ``limit`` caps that list only, fleet months and totals cover
everyone, and a customer filter keeps the fleet rank. Exact cents.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.customer_profitability_trend_cohort import KINDS as _KINDS
from kitward.customer_profitability_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.customer_profitability_trend_cohort import aggregates as _aggregates
from kitward.customer_profitability_trend_entry import entries_and_fleet as _entries_and_fleet
from kitward.customer_profitability_trend_reading import (
    DIRECTIONS as _DIRECTIONS,
)
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_profitability_trend",
    "profitability_trend_report",
    "profitability_trend_rows",
]


def profitability_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly profitability trend per customer; read-only.

    Fractional, naive or offset-less instants, reversed/empty windows
    and windows over ten years are refused. ``customer_code`` lists
    only that customer (unknown is ``customer_not_found``) at its fleet
    rank; fleet months and totals always cover every customer.
    """
    win = _report_window(starts_at, ends_at, limit, customer_code, field="customer_code")
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win

    customers = store.fetch_all("SELECT id, code, name, blocked FROM customers ORDER BY code")
    _require_known_code(
        customers, wanted, message=f"customer {wanted!r} does not exist", code="customer_not_found"
    )
    monthly, rental_counts = _aggregates(store, start_text, end_text)
    entries, fleet_months = _entries_and_fleet(customers, segments, monthly, rental_counts)

    ranked = _rank_entries(
        entries,
        lambda entry: (
            -int(entry["net_cents"]),
            -int(entry["gross_revenue_cents"]),
            str(entry["customer_code"]),
        ),
    )
    direction_counts = _direction_counts(entries, _DIRECTIONS)
    totals = {
        "customer_count": len(entries),
        "active_customer_count": sum(1 for entry in entries if entry["charge_count"]),
        "month_count": len(segments),
        **_month_sums(entries, (*_SUM_KEYS, *(f"{kind}_cents" for kind in _KINDS))),
        "direction_counts": direction_counts,
    }

    return _trend_report(ranked, "customer", win, fleet_months, totals)


profitability_trend_rows = _scoped_rows_fn(
    "customer",
    "report did not come from profitability_trend_report",
    entry_fields=("customer_code", "rank", "direction"),
    required_entry_keys=("customer_code",),
    required_period_keys=("month", "net_cents"),
)


customer_profitability_trend = _scoped_single_fn(
    profitability_trend_report, "customer", "customer_code"
)
