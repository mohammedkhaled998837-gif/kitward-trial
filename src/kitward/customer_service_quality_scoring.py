"""Customer service quality scoring: one customer's exact score.

The component weights, band thresholds, presentation rounding and
the per-customer entry shaping behind ``customer_service_quality``.
Scores are exact fractions; presentation is half-up 2dp and bands
judge the exact value.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward import customer_surveys
from kitward.timeparse import parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import threshold_band

ON_TIME_SECONDS = 2 * 3600
BANDS = ("excellent", "good", "fair", "poor", "critical")
COMPONENTS = [
    "satisfaction",
    "condition_friction",
    "billing_fairness",
    "delivery_reliability",
    "dispute_free",
]
MAXIMA = dict(zip(COMPONENTS, (40, 20, 15, 15, 10), strict=True))


def points(value: Fraction) -> float:
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return float(exact.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def band(score: Fraction) -> str:
    floors = ((85, "excellent"), (70, "good"), (50, "fair"), (35, "poor"))
    return threshold_band(score, floors, "critical")


def delivery_figures(rentals: list[dict[str, Any]]) -> tuple[int, int, int]:
    """Terminal, on-time and failed delivery counts for the rentals."""
    terminal = on_time = failed = 0
    for rental in rentals:
        for row in rental["deliveries"]:
            terminal += 1
            if row["status"] == "failed":
                failed += 1
                continue
            scheduled = parse_instant(str(row["scheduled_at"]), field="scheduled_at")
            completed = (
                parse_instant(str(row["completed_at"]), field="completed_at")
                if row["completed_at"] is not None
                else None
            )
            if completed is not None and (completed - scheduled).total_seconds() <= ON_TIME_SECONDS:
                on_time += 1
    return terminal, on_time, failed


def entry(
    customer: dict[str, Any],
    rentals: list[dict[str, Any]],
    scores: dict[int, int],
) -> dict[str, Any]:
    quoted = sum(rental["quoted_cents"] for rental in rentals)
    rental_charges = sum(rental["rental_cents"] for rental in rentals)
    friction = max(0, sum(rental["friction_cents"] for rental in rentals))
    billed = sum(rental["billed_cents"] for rental in rentals)
    own_scores = [
        scores[rental["rental_id"]] for rental in rentals if rental["rental_id"] in scores
    ]
    terminal, on_time, failed = delivery_figures(rentals)
    claim_rows = [claim for rental in rentals for claim in rental["claims"]]
    open_claims = sum(1 for claim in claim_rows if claim["status"] == "open")
    claimed = sum(int(claim["claimed_cents"]) for claim in claim_rows)

    earned: dict[str, Fraction | None] = dict.fromkeys(COMPONENTS)
    if own_scores:
        # Average rescaled from 1..5 onto 0..1, exact.
        earned["satisfaction"] = 40 * Fraction(
            sum(own_scores) - len(own_scores), 4 * len(own_scores)
        )
    if quoted > 0:
        earned["condition_friction"] = 20 * max(Fraction(0), 1 - Fraction(friction, quoted))
        overcharge = max(0, rental_charges - quoted)
        earned["billing_fairness"] = 15 * max(Fraction(0), 1 - Fraction(overcharge, quoted))
    else:
        earned["condition_friction"] = Fraction(20 if friction == 0 else 0)
        earned["billing_fairness"] = Fraction(15 if rental_charges <= 0 else 0)
    if terminal:
        earned["delivery_reliability"] = 15 * Fraction(on_time, terminal)
    if rentals:
        earned["dispute_free"] = 10 * max(Fraction(0), 1 - Fraction(len(claim_rows), len(rentals)))
    applicable = [name for name in COMPONENTS if earned[name] is not None]
    score: Fraction | None = None
    if rentals and applicable:
        total: Fraction = sum((earned[name] or Fraction(0) for name in applicable), Fraction(0))
        score = 100 * total / sum(MAXIMA[name] for name in applicable)

    low_scores = sum(1 for value in own_scores if value <= customer_surveys.LOW_SCORE)
    flags = [
        (not rentals, "no_completed_rentals"),
        (bool(rentals) and not own_scores, "no_surveys"),
        (low_scores > 0, "low_satisfaction"),
        (quoted > 0 and friction * 4 > quoted, "high_friction"),
        (rental_charges > quoted, "overcharged_vs_quote"),
        (failed > 0, "delivery_failures"),
        (terminal > 0 and on_time < terminal - failed, "late_deliveries"),
        (open_claims > 0, "open_claims"),
        (bool(customer["blocked"]), "blocked_customer"),
    ]
    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "customer_contact": customer["contact"],
        "blocked": bool(customer["blocked"]),
        "rank": None,
        "score": points(score) if score is not None else None,
        "band": band(score) if score is not None else "unrated",
        "components": {
            name: (points(value) if value is not None else None)
            for name, value in ((name, earned[name]) for name in COMPONENTS)
        },
        "component_maxima": dict(MAXIMA),
        "completed_rentals": len(rentals),
        "surveys": len(own_scores),
        "survey_coverage_percent": percent(len(own_scores), len(rentals)),
        "average_survey_score": (
            points(Fraction(sum(own_scores), len(own_scores))) if own_scores else None
        ),
        "low_satisfaction_surveys": low_scores,
        "quoted_cents": quoted,
        "rental_charges_cents": rental_charges,
        "friction_cents": friction,
        "billed_cents": billed,
        "deliveries_terminal": terminal,
        "deliveries_on_time": on_time,
        "deliveries_failed": failed,
        "claims": len(claim_rows),
        "open_claims": open_claims,
        "claimed_cents": claimed,
        "reasons": [name for applies, name in flags if applies],
        "_exact_score": score,
    }
