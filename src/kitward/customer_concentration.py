"""Customer dependency concentration: revenue, receivables, pipeline.

Read-only. The window is half-open ``[starts_at, ends_at)`` and
answers a different question from
:mod:`kitward.revenue_concentration` (which measures gross-revenue
HHI by customer, category and depot): how much of the business
depends on each customer across every exposure at once, and what
losing the largest customers would remove.

Four exposures are measured per registered customer, zero-filled:

- **window net revenue** -- charges created in the window, composed
  from :func:`kitward.customer_profitability` so it reconciles
  cent-for-cent with that report; the equally long prior window is
  measured beside it for share movement;
- **receivables at ``ends_at``** -- the settlement balance from
  charges and payments created before ``ends_at`` (payments and
  write-offs settle, ordinary refunds un-settle, deposits and
  deposit refunds are custody and never settlement, exactly as in
  :mod:`kitward.ledger`). Only a positive balance is receivables
  exposure; a credit balance is reported beside it, never netted
  against another customer's debt;
- **deposit custody at ``ends_at``** -- recorded deposit held on
  rentals checked out before ``ends_at`` less deposit refunds
  recorded before ``ends_at`` (the deposit-aging definition),
  floored per rental at zero with over-refunded rentals counted;
- **forward pipeline** -- quoted cents on confirmed reservations
  starting at or after ``ends_at``: booked future revenue that
  vanishes if the customer walks away.

The dependency score weights a customer's share of positive net
revenue at 50, share of receivables at 25 and share of pipeline
at 25, renormalised over the dimensions that have a positive
total, so a business with no receivables is scored on revenue and
pipeline alone rather than diluted by an empty dimension. Custody
is reported but not scored: it is the customer's money, not the
business's exposure. Bands on the exact score: ``dominant`` at
50 or more, ``high`` at 30, ``material`` at 20, ``moderate`` at
10, else ``low``; ``unrated`` when no dimension has a positive
total. Loss scenarios remove the top 1, 3 and 5 customers by net
revenue and state the remaining net exactly.

Shares, HHI and scores are exact fractions presented to two
decimals, half away from zero; ``None`` over a non-positive
denominator, never an invented zero. ``limit`` caps the ranked
customer list only; totals, dimensions and scenarios cover every
customer.
"""

from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward import customer_profitability
from kitward.customer_concentration_exposure import balances as _balances
from kitward.customer_concentration_exposure import custody as _custody
from kitward.customer_concentration_exposure import pipeline as _pipeline
from kitward.customer_concentration_scoring import scored_customers as _scored_customers
from kitward.customer_concentration_support import Instant
from kitward.customer_concentration_support import checked_limit as _checked_limit
from kitward.customer_concentration_support import dimension as _dimension
from kitward.customer_concentration_support import moment as _moment
from kitward.customer_concentration_support import percent as _percent
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.errors import NotFoundError, ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.validation import require_code

__all__ = [
    "Instant",
    "customer_concentration",
    "customer_concentration_report",
    "customer_concentration_rows",
]

_SCENARIO_COUNTS = (1, 3, 5)


def customer_concentration_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Customer dependency concentration for the window. Read-only.

    ``limit`` caps the ranked customer list only; totals,
    dimensions, scenarios and flags cover every customer.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    if (end - start).days > _MAX_WINDOW_DAYS:
        raise ValidationError("window is longer than 3660 days", code="bad_window")
    cap = _checked_limit(limit)
    end_text = format_instant(end)
    prior_start = start - timedelta(seconds=int((end - start).total_seconds()))

    current = customer_profitability.customer_profitability(store, start, end)
    prior = customer_profitability.customer_profitability(store, prior_start, start)
    prior_net = {str(row["customer_code"]): int(row["net_cents"]) for row in prior["customers"]}
    balances = _balances(store, end_text)
    custody, over_refunded = _custody(store, end_text)
    pipeline = _pipeline(store, end_text)

    customers, ranked, fleet = _scored_customers(
        current["customers"], prior_net, balances, custody, pipeline
    )
    net_total = fleet["net_cents"]
    positive_net_total = fleet["positive_net_cents"]
    receivables_total = fleet["receivables_cents"]
    custody_total = fleet["custody_cents"]
    pipeline_total = fleet["pipeline_cents"]

    dimensions = {
        "revenue": _dimension([max(int(c["net_cents"]), 0) for c in customers]),
        "prior_revenue": _dimension([max(int(c["prior_net_cents"]), 0) for c in customers]),
        "receivables": _dimension([int(c["receivables_cents"]) for c in customers]),
        "custody": _dimension([int(c["custody_cents"]) for c in customers]),
        "pipeline": _dimension([int(c["pipeline_cents"]) for c in customers]),
    }
    by_net = sorted(
        (c for c in customers if int(c["net_cents"]) > 0),
        key=lambda c: (-int(c["net_cents"]), str(c["customer_code"])),
    )
    scenarios: dict[str, Any] = {}
    for count in _SCENARIO_COUNTS:
        lost = by_net[:count]
        lost_net = sum(int(c["net_cents"]) for c in lost)
        scenarios[f"lose_top_{count}"] = {
            "customer_codes": [str(c["customer_code"]) for c in lost],
            "lost_net_cents": lost_net,
            "lost_share_percent": _percent(lost_net, net_total),
            "remaining_net_cents": net_total - lost_net,
            "lost_receivables_cents": sum(int(c["receivables_cents"]) for c in lost),
            "lost_pipeline_cents": sum(int(c["pipeline_cents"]) for c in lost),
        }

    flags: list[str] = []
    top_net_share = dimensions["revenue"]["top_1_share_percent"]
    if top_net_share is not None and Fraction(top_net_share) > 50:
        flags.append("single_customer_majority")
    top3_share = dimensions["revenue"]["top_3_share_percent"]
    if top3_share is not None and Fraction(top3_share) > 50:
        flags.append("top_three_majority")
    receivables_top = dimensions["receivables"]["top_1_share_percent"]
    if receivables_top is not None and Fraction(receivables_top) >= 50:
        flags.append("receivables_concentrated")
    pipeline_top = dimensions["pipeline"]["top_1_share_percent"]
    if pipeline_top is not None and Fraction(pipeline_top) >= 50:
        flags.append("pipeline_concentrated")
    if by_net and bool(by_net[0]["blocked"]):
        flags.append("largest_customer_blocked")
    if any(int(c["net_cents"]) < 0 for c in customers):
        flags.append("negative_net_customer")
    if over_refunded:
        flags.append("over_refunded_deposits")

    band_counts = {
        band: sum(1 for c in customers if c["band"] == band)
        for band in ("dominant", "high", "material", "moderate", "low", "unrated")
    }
    shown = ranked if cap is None else ranked[:cap]
    return {
        "starts_at": format_instant(start),
        "ends_at": end_text,
        "prior_starts_at": format_instant(prior_start),
        "customers": shown,
        "shown_count": len(shown),
        "truncated": len(shown) < len(ranked),
        "dimensions": dimensions,
        "scenarios": scenarios,
        "flags": flags,
        "watchlist": [str(c["customer_code"]) for c in ranked if c["band"] in ("dominant", "high")],
        "totals": {
            "customer_count": len(customers),
            "active_customer_count": sum(1 for c in customers if int(c["charge_count"]) > 0),
            "gross_cents": sum(int(c["gross_cents"]) for c in customers),
            "credits_cents": sum(int(c["credits_cents"]) for c in customers),
            "net_cents": net_total,
            "positive_net_cents": positive_net_total,
            "prior_net_cents": sum(int(c["prior_net_cents"]) for c in customers),
            "receivables_cents": receivables_total,
            "credit_balances_cents": sum(int(c["credit_balance_cents"]) for c in customers),
            "custody_cents": custody_total,
            "over_refunded_rental_count": over_refunded,
            "pipeline_cents": pipeline_total,
            "pipeline_booking_count": sum(int(c["pipeline_booking_count"]) for c in customers),
            "band_counts": band_counts,
        },
    }


def customer_concentration(
    store: Store,
    customer_code: str,
    starts_at: Instant,
    ends_at: Instant,
) -> dict[str, Any]:
    """One customer's dependency row, keeping its fleet rank.

    An unknown code is ``customer_not_found``, never an empty row.
    """
    code = require_code(customer_code, field="customer_code")
    report = customer_concentration_report(store, starts_at, ends_at)
    for customer in report["customers"]:
        if customer["customer_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "totals": report["totals"],
                "customer": customer,
            }
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


customer_concentration_rows = _customer_rows_fn(
    "dependency_percent", "customer_concentration_report"
)
