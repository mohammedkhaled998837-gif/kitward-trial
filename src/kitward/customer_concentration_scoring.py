"""Customer concentration scoring: row assembly, dependency score, rank.

The report module loads the exposures; this layer joins them into
one row per registered customer, weights each customer's shares
into the dependency score (renormalised over the dimensions with a
positive total) and ranks the fleet, cumulative dependency beside.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

from kitward.customer_concentration_support import band, percent, rounded, share

_WEIGHTS = {"revenue": 50, "receivables": 25, "pipeline": 25}


def scored_customers(
    rows: Sequence[Mapping[str, Any]],
    prior_net: Mapping[str, int],
    balances: Mapping[str, int],
    custody: Mapping[str, int],
    pipeline: Mapping[str, tuple[int, int]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, int]]:
    """Join exposures per customer, score dependency and rank.

    Returns the customer rows, the same rows ranked by dependency
    score, and the fleet totals the report assembly reads.
    """
    customers: list[dict[str, Any]] = []
    for row in rows:
        code = str(row["customer_code"])
        balance = balances.get(code, 0)
        quoted, bookings = pipeline.get(code, (0, 0))
        customers.append(
            {
                "customer_code": code,
                "name": str(row["name"]),
                "blocked": bool(row["blocked"]),
                "gross_cents": int(row["gross_revenue_cents"]),
                "credits_cents": int(row["credits_cents"]),
                "net_cents": int(row["net_cents"]),
                "prior_net_cents": prior_net.get(code, 0),
                "rental_count": int(row["rental_count"]),
                "charge_count": int(row["charge_count"]),
                "balance_cents": balance,
                "receivables_cents": max(balance, 0),
                "credit_balance_cents": max(-balance, 0),
                "custody_cents": custody.get(code, 0),
                "pipeline_cents": quoted,
                "pipeline_booking_count": bookings,
            }
        )

    positive_net_total = sum(max(int(c["net_cents"]), 0) for c in customers)
    prior_positive_total = sum(max(int(c["prior_net_cents"]), 0) for c in customers)
    net_total = sum(int(c["net_cents"]) for c in customers)
    receivables_total = sum(int(c["receivables_cents"]) for c in customers)
    custody_total = sum(int(c["custody_cents"]) for c in customers)
    pipeline_total = sum(int(c["pipeline_cents"]) for c in customers)
    dimension_totals = {
        "revenue": positive_net_total,
        "receivables": receivables_total,
        "pipeline": pipeline_total,
    }
    live_weight = sum(weight for name, weight in _WEIGHTS.items() if dimension_totals[name] > 0)

    for customer in customers:
        revenue_share = share(max(int(customer["net_cents"]), 0), positive_net_total)
        prior_share = share(max(int(customer["prior_net_cents"]), 0), prior_positive_total)
        receivables_share = share(int(customer["receivables_cents"]), receivables_total)
        pipeline_share = share(int(customer["pipeline_cents"]), pipeline_total)
        customer["net_share_percent"] = percent(int(customer["net_cents"]), net_total)
        customer["positive_net_share_percent"] = (
            None if revenue_share is None else rounded(revenue_share * 100)
        )
        customer["prior_positive_net_share_percent"] = (
            None if prior_share is None else rounded(prior_share * 100)
        )
        customer["share_change_points"] = (
            None
            if revenue_share is None or prior_share is None
            else rounded((revenue_share - prior_share) * 100)
        )
        customer["receivables_share_percent"] = (
            None if receivables_share is None else rounded(receivables_share * 100)
        )
        customer["custody_share_percent"] = percent(int(customer["custody_cents"]), custody_total)
        customer["pipeline_share_percent"] = (
            None if pipeline_share is None else rounded(pipeline_share * 100)
        )
        score: Fraction | None = None
        if live_weight > 0:
            weighted = Fraction(0)
            for name, part in (
                ("revenue", revenue_share),
                ("receivables", receivables_share),
                ("pipeline", pipeline_share),
            ):
                if part is not None:
                    weighted += _WEIGHTS[name] * part
            score = weighted * 100 / live_weight
        customer["_score"] = score
        customer["dependency_percent"] = None if score is None else rounded(score)
        customer["band"] = band(score)

    ranked = sorted(
        customers,
        key=lambda c: (
            -(c["_score"] if c["_score"] is not None else Fraction(-1)),
            -int(c["net_cents"]),
            str(c["customer_code"]),
        ),
    )
    cumulative = Fraction(0)
    for position, customer in enumerate(ranked, start=1):
        customer["rank"] = position
        score = customer.pop("_score")
        if score is not None:
            cumulative += score
            customer["cumulative_dependency_percent"] = rounded(cumulative)
        else:
            customer["cumulative_dependency_percent"] = None

    totals = {
        "net_cents": net_total,
        "positive_net_cents": positive_net_total,
        "receivables_cents": receivables_total,
        "custody_cents": custody_total,
        "pipeline_cents": pipeline_total,
    }
    return customers, ranked, totals
