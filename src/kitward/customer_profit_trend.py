"""Customer profit trend: monthly contribution after direct costs.

Read-only over ``[starts_at, ends_at)``. Each UTC month's net billed
revenue (gross charges less credits, by creation month) is reduced by
the direct costs attributable without inventing an allocation:
write-offs recorded for the customer that month, and capital wear on
assets the customer had out (lines' replacement value straight-line
over ``life_years`` 365-day years for hire time in the month; a rental
still out is worn to its due instant and counted provisional).
Maintenance is absent on purpose (orders hang off assets, not hires)
and deposits are custody, so profit is contribution after capital
wear and bad debt, not full net profit. Depreciation is exact
rational arithmetic rounded half-up once per customer-month; totals
sum those rounded months, so identities hold to the cent.

Months are zero-filled, partly covered months flagged incomplete and
never scaled up; silent months are real zeros. The trend is a
least-squares fit of monthly profit (exact fractions, two decimals),
direction judged against mean absolute profit, with fewer than two
active months ``insufficient_data``. Every customer appears, ranked
by profit, then net revenue, then code; ``limit`` caps the list only.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.customer_profit_trend_cohort import (
    Instant,
)
from kitward.customer_profit_trend_cohort import (
    blank_months as _blank_months,
)
from kitward.customer_profit_trend_cohort import (
    fill_charges as _fill_charges,
)
from kitward.customer_profit_trend_cohort import (
    fill_depreciation as _fill_depreciation,
)
from kitward.customer_profit_trend_cohort import (
    fill_writeoffs as _fill_writeoffs,
)
from kitward.customer_profit_trend_cohort import (
    segments as _segments,
)
from kitward.customer_profit_trend_support import (
    MAX_LIFE_YEARS as _MAX_LIFE_YEARS,
)
from kitward.customer_profit_trend_support import (
    checked_int as _checked_int,
)
from kitward.customer_profit_trend_support import (
    checked_limit as _checked_limit,
)
from kitward.customer_profit_trend_support import (
    finish_months as _finish_months,
)
from kitward.customer_profit_trend_support import (
    moment as _moment,
)
from kitward.customer_profit_trend_support import (
    percent as _percent,
)
from kitward.customer_profit_trend_support import (
    round_cents as _round_cents,
)
from kitward.customer_profit_trend_support import (
    rounded as _rounded,
)
from kitward.customer_profit_trend_support import (
    trend as _trend,
)
from kitward.scoped_trend_support import customer_entry_head as _customer_entry_head
from kitward.scoped_trend_support import direction_counts as _direction_counts
from kitward.scoped_trend_support import fleet_months as _fleet_months
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

__all__ = [
    "Instant",
    "customer_profit_trend",
    "customer_profit_trend_report",
    "customer_profit_trend_rows",
]

_SUM_KEYS = (
    "gross_revenue_cents",
    "credits_cents",
    "net_revenue_cents",
    "writeoff_cents",
    "depreciation_cents",
    "direct_costs_cents",
    "profit_cents",
    "charge_count",
)


def customer_profit_trend_report(
    store: Store, starts_at: Instant, ends_at: Instant, *, life_years: int = 10,
    customer_code: str | None = None, limit: int | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Monthly customer profit trend; read-only.

    Fractional, naive or offset-less instants, reversed/empty windows
    and windows over ten years are refused. ``customer_code`` lists
    only that customer (unknown is ``customer_not_found``) at its fleet
    rank; fleet months and totals always cover every customer.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    require_window_cap(start, end)
    checked_life = _checked_int(life_years, field="life_years", minimum=1, maximum=_MAX_LIFE_YEARS)
    checked_limit = _checked_limit(limit)
    wanted = None if customer_code is None else require_code(customer_code, field="customer_code")
    start_text, end_text = format_instant(start), format_instant(end)
    segments = _segments(start, end)
    month_index = {month: index for index, (month, *_rest) in enumerate(segments)}

    customers = store.fetch_all("SELECT id, code, name, blocked FROM customers ORDER BY code")
    _require_known_code(
        customers, wanted, message=f"customer {wanted!r} does not exist", code="customer_not_found"
    )
    buckets = {int(row["id"]): _blank_months(segments) for row in customers}
    rental_counts = _fill_charges(store, start_text, end_text, buckets, month_index)
    _fill_writeoffs(store, start_text, end_text, buckets, month_index)
    provisional = _fill_depreciation(store, segments, checked_life, buckets)

    # Fleet profit per month first, so shares can be derived while
    # finishing each customer; rounding matches _finish_months exactly.
    fleet_profit = [0] * len(segments)
    for months in buckets.values():
        for index, month in enumerate(months):
            fleet_profit[index] += (
                int(month["net_revenue_cents"])
                - int(month["writeoff_cents"])
                - _round_cents(month["_depreciation"])
            )

    entries: list[dict[str, Any]] = []
    for customer in customers:
        customer_id = int(customer["id"])
        months = buckets[customer_id]
        _finish_months(months, fleet_profit)
        entry: dict[str, Any] = {
            **_customer_entry_head(customer), "months": months,
            "rental_count": rental_counts.get(customer_id, 0),
            "provisional_rental_count": provisional.get(customer_id, 0),
        }  # fmt: skip
        entry.update(_month_sums(months, _SUM_KEYS))
        entry["hire_days"] = _rounded(sum(
            (Fraction(str(month["hire_days"])) for month in months), Fraction(0)))  # fmt: skip
        entry["margin_percent"] = _percent(int(entry["profit_cents"]),
                                           int(entry["net_revenue_cents"]))  # fmt: skip
        entry["writeoff_rate_percent"] = _percent(int(entry["writeoff_cents"]),
                                                  int(entry["gross_revenue_cents"]))  # fmt: skip
        entry.update(_trend(months))
        entry["reasons"] = [
            reason
            for reason, present in (
                ("loss_making", entry["profit_cents"] < 0),
                ("profit_declining", entry["direction"] == "declining"),
                ("writeoff_present", bool(entry["writeoff_cents"])),
                ("provisional_rentals", bool(entry["provisional_rental_count"])),
                ("no_activity", not entry["active_month_count"]),
            )
            if present
        ]
        entries.append(entry)

    entries = _rank_entries(
        entries,
        lambda entry: (
            -int(entry["profit_cents"]),
            -int(entry["net_revenue_cents"]),
            str(entry["customer_code"]),
        ),
    )
    total_profit = sum(int(entry["profit_cents"]) for entry in entries)
    for entry in entries:
        entry["share_of_fleet_profit_percent"] = _percent(int(entry["profit_cents"]), total_profit)

    def blank_fleet(segment: Any) -> dict[str, Any]:
        seg_month, seg_start, seg_end, complete = segment
        return {
            "month": seg_month,
            "complete": complete,
            "starts_at": format_instant(seg_start),
            "ends_at": format_instant(seg_end),
        }

    def fill_fleet(fleet: dict[str, Any], index: int, segment: Any) -> None:
        fleet["margin_percent"] = _percent(
            int(fleet["profit_cents"]), int(fleet["net_revenue_cents"])
        )

    fleet_months = _fleet_months(entries, segments, blank_fleet, _SUM_KEYS, fill_fleet)  # type: ignore[arg-type]

    totals: dict[str, Any] = {
        "customer_count": len(entries),
        "active_customer_count": sum(1 for entry in entries if entry["active_month_count"]),
        "profitable_customer_count": sum(1 for entry in entries if entry["profit_cents"] > 0),
        "loss_making_customer_count": sum(1 for entry in entries if entry["profit_cents"] < 0),
        "rental_count": sum(int(entry["rental_count"]) for entry in entries),
        "provisional_rental_count": sum(
            int(entry["provisional_rental_count"]) for entry in entries
        ),
        "direction_counts": _direction_counts(
            entries, ("improving", "stable", "declining", "insufficient_data")
        ),
    }
    totals.update(_month_sums(entries, _SUM_KEYS))
    totals["margin_percent"] = _percent(int(totals["profit_cents"]),
                                        int(totals["net_revenue_cents"]))  # fmt: skip

    listed, _truncated = _select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=checked_limit
    )
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "life_years": checked_life,
        "months": fleet_months,
        "customers": listed,
        "totals": totals,
    }


def customer_profit_trend(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant,
    *, life_years: int = 10,
) -> dict[str, Any]:  # fmt: skip
    """One customer's entry at fleet rank, with fleet months and totals."""
    report = customer_profit_trend_report(
        store, starts_at, ends_at, life_years=life_years, customer_code=customer_code
    )
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "life_years": report["life_years"],
        "customer": report["customers"][0],
        "months": report["months"],
        "totals": report["totals"],
    }


customer_profit_trend_rows = _scoped_rows_fn(
    "customer",
    "report was not produced by this module",
    entry_fields=("rank", "customer_code"),
    required_entry_keys=(),
    required_period_keys=(),
    foreign_report_ok=False,
)
