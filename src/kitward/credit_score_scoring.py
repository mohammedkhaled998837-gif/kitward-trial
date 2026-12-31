"""Scoring for customer credit scores.

Split from kitward.customer_credit_score at the scoring seam: one
customer's allocated obligations become the four exact components,
band, confidence, reasons and recommended limit.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as _SECONDS_PER_DAY
from kitward.credit_score_allocation import Episode as _Episode
from kitward.credit_score_allocation import allocate as _allocate
from kitward.ledger_rows import owed_extra_cents, owed_outstanding
from kitward.timeparse import parse_instant
from kitward.trend_support import rounded_places as two_decimals
from kitward.trend_support import threshold_band

_LATE_HORIZON_DAYS = 60
_LIMIT_FACTORS = {
    "excellent": Fraction(2),
    "good": Fraction(3, 2),
    "fair": Fraction(1),
    "poor": Fraction(1, 2),
    "critical": Fraction(0),
    "unrated": Fraction(0),
}


def band(score: Fraction | None) -> str:
    if score is None:
        return "unrated"
    floors = ((85, "excellent"), (70, "good"), (55, "fair"), (40, "poor"))
    return threshold_band(score, floors, "critical")


def score_row(
    customer: dict[str, Any],
    rental_rows: list[dict[str, Any]],
    events: list[dict[str, Any]],
    deposit_refunded_cents: int,
    moment: datetime,
    terms_days: int,
) -> dict[str, Any]:
    episodes = [
        _Episode(row, terms_days)
        for row in rental_rows
        if int(row["charges_cents"]) + owed_extra_cents(row) > 0
    ]
    episodes.sort(key=lambda episode: (episode.deadline, episode.rental_id))
    credit_cents, unallocated_refunds = _allocate(episodes, events)

    charges_cents = sum(int(row["charges_cents"]) for row in rental_rows)
    settlements_cents = sum(int(event["signed_cents"]) for event in events)
    balance_cents = owed_outstanding(
        charges_cents, sum(owed_extra_cents(r) for r in rental_rows), settlements_cents
    )
    deposit_held_cents = sum(int(r["deposit_held_cents"]) for r in rental_rows)
    deposit_held_cents -= deposit_refunded_cents
    obligations_cents = sum(episode.obligation_cents for episode in episodes)
    allocated_cents = sum(episode.allocated_cents for episode in episodes)
    writeoff_cents = sum(episode.writeoff_cents for episode in episodes)
    limit_cents = int(customer["credit_limit_cents"])
    blocked = bool(customer["blocked"])

    due = [episode for episode in episodes if episode.deadline <= moment]
    settled = [episode for episode in episodes if episode.settled_at is not None]
    overdue = [episode for episode in due if episode.outstanding_cents > 0]
    overdue_cents = sum(episode.outstanding_cents for episode in overdue)
    oldest_overdue_days = max(
        (int((moment - e.deadline).total_seconds()) // _SECONDS_PER_DAY for e in overdue),
        default=None,
    )

    # Timeliness over obligations that are settled or past deadline.
    judged = [episode for episode in episodes if episode.settled_at or episode.deadline <= moment]
    late_weighted = Fraction(0)
    late_days_weighted = Fraction(0)
    judged_cents = sum(episode.obligation_cents for episode in judged)
    on_time = 0
    max_late_days = 0
    for episode in judged:
        end = episode.settled_at if episode.settled_at is not None else moment
        late_seconds = max(0, int((end - episode.deadline).total_seconds()))
        late_days = Fraction(late_seconds, _SECONDS_PER_DAY)
        if late_seconds == 0:
            on_time += 1
        max_late_days = max(max_late_days, late_seconds // _SECONDS_PER_DAY)
        factor = max(Fraction(0), 1 - late_days / _LATE_HORIZON_DAYS)
        late_weighted += factor * episode.obligation_cents
        late_days_weighted += late_days * episode.obligation_cents
    timeliness = Fraction(40) * late_weighted / judged_cents if judged_cents else Fraction(40)
    average_late_days = two_decimals(late_days_weighted / judged_cents) if judged_cents else None

    completeness_base = due + [episode for episode in settled if episode.deadline > moment]
    completeness_cents = sum(episode.obligation_cents for episode in completeness_base)
    settled_cents = sum(episode.allocated_cents for episode in completeness_base)
    completeness = (
        Fraction(25 * settled_cents, completeness_cents) if completeness_cents else Fraction(25)
    )
    # Against a limit, utilisation is balance headroom; without one it
    # is overdue money against lifetime obligations.
    exposed = max(balance_cents, 0) if limit_cents else overdue_cents
    denominator = limit_cents or obligations_cents
    utilisation = (
        Fraction(20) * (1 - Fraction(min(exposed, denominator), denominator))
        if denominator
        else Fraction(20)
    )
    utilisation_percent = (
        two_decimals(Fraction(balance_cents * 100, limit_cents)) if limit_cents else None
    )

    writeoff_component = (
        Fraction(15) * (1 - min(Fraction(1), Fraction(2 * writeoff_cents, obligations_cents)))
        if obligations_cents
        else Fraction(15)
    )

    score = timeliness + completeness + utilisation + writeoff_component if episodes else None
    score_band = band(score)
    confidence = "high" if len(episodes) >= 6 else "medium" if len(episodes) >= 3 else "low"

    reasons: list[str] = []
    if not episodes:
        reasons.append("no_payment_history")
    else:
        flags = (
            (max_late_days >= 30, "severe_lateness"),
            (0 < max_late_days < 30, "late_payments"),
            (overdue_cents > 0, "currently_overdue"),
            (writeoff_cents > 0, "writeoffs"),
            (limit_cents > 0 and balance_cents > limit_cents, "over_credit_limit"),
            (confidence == "low", "thin_history"),
        )
        reasons.extend(reason for applies, reason in flags if applies)
        if not reasons:
            reasons.append("clean_record")
    if blocked:
        reasons.append("blocked")

    first_checkout = min((str(row["checked_out_at"]) for row in rental_rows), default=None)
    if first_checkout is not None and obligations_cents:
        active_days = max(
            1,
            int((moment - parse_instant(first_checkout, field="checked_out_at")).total_seconds())
            // _SECONDS_PER_DAY,
        )
        monthly = Fraction(obligations_cents * 30, active_days)
    else:
        monthly = Fraction(0)
    recommended = monthly * _LIMIT_FACTORS[score_band]

    return {
        "customer_code": str(customer["code"]),
        "name": str(customer["name"]),
        "contact": str(customer["contact"]),
        "blocked": blocked,
        "credit_limit_cents": limit_cents,
        "score": two_decimals(score) if score is not None else None,
        "band": score_band,
        "confidence": confidence,
        "reasons": reasons,
        "components": {
            "timeliness": two_decimals(timeliness),
            "completeness": two_decimals(completeness),
            "utilisation": two_decimals(utilisation),
            "writeoff_conduct": two_decimals(writeoff_component),
        },
        "obligations": len(episodes),
        "obligations_cents": obligations_cents,
        "settled_obligations": len(settled),
        "due_obligations": len(due),
        "on_time_obligations": on_time,
        "on_time_rate_percent": (
            two_decimals(Fraction(on_time * 100, len(judged))) if judged else None
        ),
        "average_late_days": average_late_days,
        "max_late_days": max_late_days if judged else None,
        "allocated_cents": allocated_cents,
        "unallocated_credit_cents": credit_cents,
        "unallocated_refunds_cents": unallocated_refunds,
        "writeoff_cents": writeoff_cents,
        "charges_cents": charges_cents,
        "settlements_cents": settlements_cents,
        "balance_cents": balance_cents,
        "deposit_held_cents": deposit_held_cents,
        "overdue_cents": overdue_cents,
        "overdue_obligations": len(overdue),
        "oldest_overdue_days": oldest_overdue_days,
        "utilisation_percent": utilisation_percent,
        "average_monthly_obligations_cents": int(monthly),
        "recommended_limit_cents": int(recommended),
        "_exact_score": score,
    }
