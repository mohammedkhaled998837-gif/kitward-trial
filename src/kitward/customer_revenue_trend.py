"""Customer revenue trend: monthly billed revenue and run rate.

Read-only over the half-open window ``[starts_at, ends_at)``. A charge
belongs to the UTC month in which it was created, so customer months
and fleet months reconcile cent-for-cent to every charge in the
window. Positive charges are gross billed revenue, negative charges
are credits, and net is gross less credits. The mix divides net into
core (``rental`` + ``delivery``), friction (``late`` + ``damage`` +
``cleaning``) and ``other``. Payments are cash settlement and deposits
are custody; neither is revenue and neither appears here.

The monthly billed series, slope, momentum and volatility come from
:func:`kitward.customer_profitability_trend.profitability_trend_report`,
whose net is the same billed figure before any cost allocation. This
report adds the revenue-specific reading of that series: trailing
three-month rolling net and its annualised run rate (exactly four
times the rolling net, a run rate rather than a forecast), average
net per billed rental and per charge, first/second-half share
movement, deterministic flags, and fleet gross-revenue concentration
(top customer share and HHI). Concentration uses gross, because
signed net shares would make a credit-heavy customer look like a
concentration risk.

Months are zero-filled UTC calendar months intersecting the window;
partly covered months are flagged ``complete: False`` and never
scaled up, and silent months are real zeros. Every registered
customer appears, blocked customers flagged. Rows rank by net, then
gross, then code; ``limit`` caps that list only, fleet months and
totals cover everyone, and a customer filter keeps the fleet rank.
Exact cents throughout, ratios at two decimals from exact fractions.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import customer_profitability_trend
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import select_entries as _select_entries
from kitward.store import Store
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import flags
from kitward.trend_support import percent as _percent
from kitward.trend_support import rounded as _rounded
from kitward.validation import require_code

Instant = datetime | str


def _average(total: int, count: int) -> float | None:
    """Exact average cents at two decimals, or ``None`` for no items."""
    return None if count == 0 else _rounded(Fraction(total, count))


def _decorate_months(months: list[dict[str, Any]]) -> None:
    """Rolling three-month net and per-rental/per-charge yield."""
    nets = [int(month["net_cents"]) for month in months]
    for index, month in enumerate(months):
        rolling = sum(nets[index - 2 : index + 1]) if index >= 2 else None
        month["rolling_3m_net_cents"] = rolling
        month["rolling_3m_average_cents"] = (
            None if rolling is None else _rounded(Fraction(rolling, 3))
        )
        month["average_net_per_rental_cents"] = _average(nets[index], int(month["rental_count"]))
        month["average_net_per_charge_cents"] = _average(nets[index], int(month["charge_count"]))
        previous_rolling = sum(nets[index - 3 : index]) if index >= 3 else None
        month["rolling_3m_change_cents"] = (
            None if rolling is None or previous_rolling is None else rolling - previous_rolling
        )
        month["rolling_3m_change_percent"] = (
            None
            if rolling is None or previous_rolling in (None, 0)
            else _rounded(Fraction((rolling - previous_rolling) * 100, abs(previous_rolling)))
        )


def _concentration(
    gross_by_code: Mapping[str, int],
) -> tuple[str | None, float | None, float | None]:
    """Top gross customer, its share, and gross HHI on a 0--10000 scale."""
    total = sum(gross_by_code.values())
    if total <= 0:
        return None, None, None
    code, gross = min(gross_by_code.items(), key=lambda item: (-item[1], item[0]))
    hhi = _rounded(
        Fraction(10000 * sum(value * value for value in gross_by_code.values()), total * total)
    )
    return code, _percent(gross, total), hhi


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside the figures, never instead of them."""
    gross = int(entry["gross_revenue_cents"])
    net = int(entry["net_cents"])
    share_change = entry["share_change_points"]
    coefficient = entry["coefficient_of_variation_percent"]
    checks = [
        (entry["direction"] == "declining", "declining"),
        (net < 0, "negative_net"),
        (not entry["charge_count"], "no_revenue"),
        (gross > 0 and int(entry["credits_cents"]) * 10 > gross, "credits_high"),
        (net > 0 and int(entry["friction_cents"]) * 4 > net, "friction_high"),
        (share_change is not None and share_change < -5, "share_falling"),
        (coefficient is not None and coefficient > 50, "volatile"),
        (bool(entry["blocked"]), "blocked_customer"),
    ]
    return flags(checks)


def revenue_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly billed-revenue trend per customer; read-only.

    Fractional, naive or offset-less instants, reversed or empty
    windows, and windows over ten years are refused. A customer
    filter lists only that customer at its fleet rank; fleet months
    and totals always cover every registered customer.
    """
    checked_limit = _checked_limit(limit)
    wanted = None if customer_code is None else require_code(customer_code, field="customer_code")
    report = customer_profitability_trend.profitability_trend_report(store, starts_at, ends_at)
    entries: list[dict[str, Any]] = report["customers"]
    _require_known_code(
        entries,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
        key="customer_code",
    )
    fleet_months: list[dict[str, Any]] = report["fleet_months"]
    half = len(fleet_months) // 2
    fleet_first = sum(int(month["net_cents"]) for month in fleet_months[:half])
    fleet_second = sum(int(month["net_cents"]) for month in fleet_months[half:])

    for entry in entries:
        _decorate_months(entry["months"])
        rolling = entry["months"][-1]["rolling_3m_net_cents"] if entry["months"] else None
        entry["latest_rolling_3m_net_cents"] = rolling
        entry["latest_rolling_3m_average_cents"] = (
            None if rolling is None else _rounded(Fraction(int(rolling), 3))
        )
        entry["annualised_run_rate_cents"] = None if rolling is None else int(rolling) * 4
        nets = [int(month["net_cents"]) for month in entry["months"]]
        prior_quarter = sum(nets[-6:-3]) if len(nets) >= 6 else None
        entry["prior_quarter_net_cents"] = prior_quarter
        entry["quarter_change_cents"] = (
            None if rolling is None or prior_quarter is None else int(rolling) - prior_quarter
        )
        entry["quarter_change_percent"] = (
            None
            if rolling is None or prior_quarter in (None, 0)
            else _rounded(Fraction((int(rolling) - prior_quarter) * 100, abs(prior_quarter)))
        )
        entry["gross_share_percent"] = _percent(
            int(entry["gross_revenue_cents"]), int(report["totals"]["gross_revenue_cents"])
        )
        entry["core_share_percent"] = _percent(int(entry["core_cents"]), int(entry["net_cents"]))
        first_share = _percent(int(entry["first_half_net_cents"] or 0), fleet_first)
        second_share = _percent(int(entry["second_half_net_cents"]), fleet_second)
        entry["first_half_share_percent"] = first_share if half else None
        entry["second_half_share_percent"] = second_share
        entry["share_change_points"] = (
            None
            if not half or first_share is None or second_share is None
            else round(second_share - first_share, 2)
        )
        entry["average_net_per_rental_cents"] = _average(
            int(entry["net_cents"]), int(entry["rental_count"])
        )
        entry["average_net_per_charge_cents"] = _average(
            int(entry["net_cents"]), int(entry["charge_count"])
        )
        entry["reasons"] = _reasons(entry)

    _decorate_months(fleet_months)
    for index, fleet_month in enumerate(fleet_months):
        top_code, top_share, hhi = _concentration(
            {
                str(entry["customer_code"]): int(entry["months"][index]["gross_revenue_cents"])
                for entry in entries
            }
        )
        fleet_month["average_net_per_active_customer_cents"] = _average(
            int(fleet_month["net_cents"]), int(fleet_month["active_customer_count"])
        )
        fleet_month["active_customer_share_percent"] = _percent(
            int(fleet_month["active_customer_count"]), len(entries)
        )
        fleet_month["top_gross_customer"] = top_code
        fleet_month["top_gross_share_percent"] = top_share
        fleet_month["gross_hhi"] = hhi

    top_gross, top_gross_share, gross_hhi = _concentration(
        {str(entry["customer_code"]): int(entry["gross_revenue_cents"]) for entry in entries}
    )
    fleet_rolling = fleet_months[-1]["rolling_3m_net_cents"] if fleet_months else None
    report["totals"].update(
        {
            "top_customer": entries[0]["customer_code"] if entries else None,
            "top_gross_customer": top_gross,
            "top_gross_share_percent": top_gross_share,
            "gross_hhi": gross_hhi,
            "latest_rolling_3m_net_cents": fleet_rolling,
            "annualised_run_rate_cents": (
                None if fleet_rolling is None else int(fleet_rolling) * 4
            ),
        }
    )
    selected, truncated = _select_entries(
        entries, code_key="customer_code", wanted=wanted, limit=checked_limit
    )
    report["customers"] = selected
    report["customer_count"] = len(selected)
    report["truncated"] = truncated
    return report


revenue_trend_rows = _scoped_rows_fn(
    "customer",
    "report did not come from revenue_trend_report",
    entry_fields=("customer_code", "rank", "direction"),
    required_entry_keys=("customer_code",),
    required_period_keys=("month", "net_cents"),
)


customer_revenue_trend = _scoped_single_fn(revenue_trend_report, "customer", "customer_code")
