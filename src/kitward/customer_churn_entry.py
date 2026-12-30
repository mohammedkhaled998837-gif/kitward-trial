"""Per-customer churn entry shaping, split from :mod:`kitward.customer_churn`.

One loaded history row plus the customer's completed return instants
become one judged entry: recency band against the caller's thresholds,
engagement overrides, median-gap overdue ratio, recent-versus-prior
window counts, and the deterministic reasons beside the status. The
band view repeats one status longest-absent first for win-back work.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from itertools import pairwise
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.trend_support import rounded as two_decimals


def customer_head(history: dict[str, Any]) -> dict[str, Any]:
    """The identity head every churn entry starts with, in order."""
    return {
        "customer_code": str(history["customer_code"]),
        "name": str(history["name"]),
        "contact": str(history["contact"]),
        "blocked": bool(history["blocked"]),
        "registered_at": history["registered_at"],
    }


def median_gap_seconds(returns: list[datetime]) -> Fraction | None:
    gaps = sorted(int((later - earlier).total_seconds()) for earlier, later in pairwise(returns))
    if not gaps:
        return None
    middle = len(gaps) // 2
    if len(gaps) % 2:
        return Fraction(gaps[middle])
    return Fraction(gaps[middle - 1] + gaps[middle], 2)


def row(
    history: dict[str, Any],
    returns: list[datetime],
    moment: datetime,
    at_risk_days: int,
    churned_days: int,
) -> dict[str, Any]:
    completed = int(history["completed_rentals"])
    rentals_out = int(history["rentals_out"])
    upcoming = int(history["upcoming_bookings"])
    last_returned = returns[-1] if returns else None
    recency_seconds = (
        int((moment - last_returned).total_seconds()) if last_returned is not None else None
    )
    recency_days = recency_seconds // SECONDS_PER_DAY if recency_seconds is not None else None
    median_gap = median_gap_seconds(returns)
    overdue_ratio = (
        two_decimals(Fraction(recency_seconds) / median_gap)
        if recency_seconds is not None and median_gap
        else None
    )
    window = timedelta(days=at_risk_days)
    recent = sum(1 for instant in returns if moment - window < instant <= moment)
    prior = sum(1 for instant in returns if moment - 2 * window < instant <= moment - window)

    reasons: list[str] = []
    if rentals_out:
        status = "active"
        reasons.append("currently_out")
    elif upcoming:
        status = "active"
        reasons.append("upcoming_booking")
    elif completed == 0:
        status = "never_rented"
        reasons.append("never_rented")
    elif recency_days is not None and recency_days >= churned_days:
        status = "churned"
        reasons.append("recency_churned")
    elif recency_days is not None and recency_days >= at_risk_days:
        status = "at_risk"
        reasons.append("recency_at_risk")
    else:
        status = "active"
        reasons.append("recent_return")
    if overdue_ratio is not None and overdue_ratio >= 2 and status != "active":
        reasons.append("overdue_vs_typical_gap")
    if prior > 0 and recent < prior and status != "active":
        reasons.append("declining_frequency")
    if history["blocked"]:
        reasons.append("blocked")

    return {
        **customer_head(history),
        "status": status,
        "reasons": reasons,
        "completed_rentals": completed,
        "rentals_out": rentals_out,
        "upcoming_bookings": upcoming,
        "next_booking_at": history["next_booking_at"],
        "first_rental_at": history["first_rental_at"],
        "last_checkout_at": history["last_checkout_at"],
        "last_returned_at": history["last_returned_at"],
        "recency_seconds": recency_seconds,
        "recency_days": recency_days,
        "median_gap_days": (
            two_decimals(median_gap / SECONDS_PER_DAY) if median_gap is not None else None
        ),
        "overdue_ratio": overdue_ratio,
        "completed_recent_window": recent,
        "completed_prior_window": prior,
        "spend_cents": int(history["spend_cents"]),
    }


def band(rows: list[dict[str, Any]], status: str) -> list[dict[str, Any]]:
    """One band's customers, longest absent first, then most valuable."""
    members = [entry for entry in rows if entry["status"] == status]
    members.sort(
        key=lambda entry: (
            -(entry["recency_seconds"] if entry["recency_seconds"] is not None else -1),
            -int(entry["spend_cents"]),
            str(entry["customer_code"]),
        )
    )
    return [
        {
            "customer_code": entry["customer_code"],
            "name": entry["name"],
            "contact": entry["contact"],
            "blocked": entry["blocked"],
            "last_returned_at": entry["last_returned_at"],
            "recency_days": entry["recency_days"],
            "completed_rentals": entry["completed_rentals"],
            "spend_cents": entry["spend_cents"],
            "overdue_ratio": entry["overdue_ratio"],
            "reasons": entry["reasons"],
        }
        for entry in members
    ]
