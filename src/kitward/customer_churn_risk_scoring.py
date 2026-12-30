"""Per-customer scoring for customer churn-risk reports.

Exact component scoring and row shaping for one customer, split
from :mod:`kitward.customer_churn_risk` so report assembly stays
separate from the scoring judgement.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_churn_entry import median_gap_seconds as median_gap_seconds
from kitward.trend_support import rounded as two_decimals
from kitward.trend_support import threshold_band

BANDS = ("critical", "high", "elevated", "watch", "low", "unrated")
SECONDS_PER_DAY = 86_400


def decline_points(recent: int, prior: int, maximum: int) -> Fraction:
    """Points for the lost share of a positive prior window."""
    if prior <= 0 or recent >= prior:
        return Fraction(0)
    return Fraction(maximum * (prior - recent), prior)


def band(score: Fraction) -> str:
    floors = ((75, "critical"), (55, "high"), (35, "elevated"), (15, "watch"))
    return threshold_band(score, floors, "low")


def row(
    history: dict[str, Any],
    returns: list[datetime],
    moment: datetime,
    window_days: int,
) -> dict[str, Any]:
    completed = int(history["completed_rentals"])
    rentals_out = int(history["rentals_out"])
    upcoming = int(history["upcoming_bookings"])
    engaged = rentals_out > 0 or upcoming > 0
    spend = int(history["spend_cents"])
    gross = int(history["gross_cents"])
    friction = int(history["friction_cents"])
    balance = spend - int(history["settled_cents"])
    trailing = int(history["spend_trailing_cents"])
    last_returned = returns[-1] if returns else None
    recency_seconds = (
        int((moment - last_returned).total_seconds()) if last_returned is not None else None
    )
    median_gap = median_gap_seconds(returns)
    cadence_basis = "median" if median_gap else "window_fallback"
    expected_gap = median_gap if median_gap else Fraction(window_days * SECONDS_PER_DAY)
    overdue_ratio = (
        Fraction(recency_seconds) / expected_gap if recency_seconds is not None else None
    )

    reasons: list[str] = []
    if rentals_out:
        reasons.append("currently_out")
    if upcoming:
        reasons.append("upcoming_booking")
    if history["blocked"]:
        reasons.append("blocked")

    if completed == 0:
        reasons.append("never_rented")
        return {
            "customer_code": str(history["customer_code"]),
            "name": str(history["name"]),
            "contact": str(history["contact"]),
            "blocked": bool(history["blocked"]),
            "registered_at": history["registered_at"],
            "band": "unrated",
            "risk_score": None,
            "components": None,
            "reasons": reasons,
            "completed_rentals": 0,
            "rentals_out": rentals_out,
            "upcoming_bookings": upcoming,
            "last_returned_at": None,
            "recency_days": None,
            "median_gap_days": None,
            "cadence_basis": cadence_basis,
            "overdue_ratio": None,
            "completed_recent_window": int(history["completed_recent"]),
            "completed_prior_window": int(history["completed_prior"]),
            "spend_recent_cents": int(history["spend_recent_cents"]),
            "spend_prior_cents": int(history["spend_prior_cents"]),
            "spend_cents": spend,
            "spend_trailing_365_cents": trailing,
            "balance_cents": balance,
            "value_at_risk_cents": 0,
            "_score_exact": None,
        }

    recency_points = Fraction(0)
    if overdue_ratio is not None and not engaged:
        recency_points = 40 * min(overdue_ratio, Fraction(3)) / 3
    frequency_points = decline_points(
        int(history["completed_recent"]), int(history["completed_prior"]), 20
    )
    spend_points = decline_points(
        int(history["spend_recent_cents"]), int(history["spend_prior_cents"]), 15
    )
    friction_points = Fraction(0)
    if gross > 0 and friction > 0:
        friction_points = 10 * min(Fraction(1), Fraction(2 * friction, gross))
    balance_points = Fraction(0)
    if balance > 0:
        balance_points = (
            10 * min(Fraction(1), Fraction(balance, spend)) if spend > 0 else Fraction(10)
        )
    engagement_points = Fraction(0) if engaged else Fraction(5)
    components = {
        "recency": recency_points,
        "frequency_decline": frequency_points,
        "spend_decline": spend_points,
        "friction": friction_points,
        "balance_pressure": balance_points,
        "engagement_gap": engagement_points,
    }
    score = sum(components.values(), Fraction(0))

    if overdue_ratio is not None and overdue_ratio >= 2 and not engaged:
        reasons.append("overdue_vs_cadence")
    if frequency_points > 0:
        reasons.append("frequency_decline")
    if spend_points > 0:
        reasons.append("spend_decline")
    if gross > 0 and friction * 4 >= gross:
        reasons.append("friction_heavy")
    if balance > 0:
        reasons.append("balance_outstanding")
    if not engaged:
        reasons.append("no_engagement")

    value_at_risk = 0
    if trailing > 0:
        exact = Fraction(trailing) * score / 100
        value_at_risk = int(exact + Fraction(1, 2))  # half-up, non-negative

    return {
        "customer_code": str(history["customer_code"]),
        "name": str(history["name"]),
        "contact": str(history["contact"]),
        "blocked": bool(history["blocked"]),
        "registered_at": history["registered_at"],
        "band": band(score),
        "risk_score": two_decimals(score),
        "components": {name: two_decimals(points) for name, points in components.items()},
        "reasons": reasons,
        "completed_rentals": completed,
        "rentals_out": rentals_out,
        "upcoming_bookings": upcoming,
        "last_returned_at": history["last_returned_at"],
        "recency_days": (
            recency_seconds // SECONDS_PER_DAY if recency_seconds is not None else None
        ),
        "median_gap_days": (
            two_decimals(median_gap / SECONDS_PER_DAY) if median_gap is not None else None
        ),
        "cadence_basis": cadence_basis,
        "overdue_ratio": two_decimals(overdue_ratio) if overdue_ratio is not None else None,
        "completed_recent_window": int(history["completed_recent"]),
        "completed_prior_window": int(history["completed_prior"]),
        "spend_recent_cents": int(history["spend_recent_cents"]),
        "spend_prior_cents": int(history["spend_prior_cents"]),
        "spend_cents": spend,
        "spend_trailing_365_cents": trailing,
        "balance_cents": balance,
        "value_at_risk_cents": value_at_risk,
        "_score_exact": score,
    }
