"""Customer payment-risk row scoring from a replayed ledger."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_churn_risk_scoring import band as band
from kitward.customer_payment_risk_ledger import SECONDS_PER_DAY, Ledger
from kitward.timeparse import format_instant
from kitward.trend_support import rounded as two_decimals

BUCKETS = ("current_0_30", "days_31_60", "days_61_90", "over_90")


def row(customer: dict[str, Any], ledger: Ledger, moment: datetime) -> dict[str, Any]:
    balance = ledger.balance_cents
    gross = ledger.gross_cents
    net_billed = gross - ledger.credit_cents
    open_lots = [lot for lot in ledger.lots if lot.open_cents > 0]
    buckets = {name: 0 for name in BUCKETS}
    overdue_cents = 0
    for lot in open_lots:
        age = int((moment - lot.created_at).total_seconds())
        days = age // SECONDS_PER_DAY
        bucket = BUCKETS[0 if days <= 30 else 1 if days <= 60 else 2 if days <= 90 else 3]
        buckets[bucket] += lot.open_cents
        if age > 30 * SECONDS_PER_DAY:
            overdue_cents += lot.open_cents
    oldest = open_lots[0] if open_lots else None
    oldest_age_days = (
        int((moment - oldest.created_at).total_seconds()) // SECONDS_PER_DAY if oldest else None
    )
    paid_within = ledger.paid_within_30_cents()
    credit_limit = int(customer["credit_limit_cents"])

    reasons: list[str] = []
    if customer["blocked"]:
        reasons.append("blocked")

    base: dict[str, Any] = {
        "customer_code": str(customer["code"]),
        "name": str(customer["name"]),
        "contact": str(customer["contact"]),
        "blocked": bool(customer["blocked"]),
        "credit_limit_cents": credit_limit,
        "gross_billed_cents": gross,
        "credit_cents": ledger.credit_cents,
        "net_billed_cents": net_billed,
        "net_cash_cents": ledger.cash_paid_cents - ledger.refund_cents,
        "writeoff_cents": ledger.writeoff_cents,
        "balance_cents": balance,
        "open_cents": ledger.open_cents,
        "unallocated_cents": ledger.unallocated_cents,
        "open_lot_count": len(open_lots),
        "oldest_open_at": format_instant(oldest.created_at) if oldest else None,
        "oldest_age_days": oldest_age_days,
        "aging_buckets_cents": buckets,
        "overdue_cents": overdue_cents,
        "paid_within_30_cents": paid_within,
        "paid_within_30_percent": (
            two_decimals(Fraction(100 * paid_within, gross)) if gross else None
        ),
        "credit_utilization_percent": (
            two_decimals(Fraction(100 * max(balance, 0), credit_limit)) if credit_limit else None
        ),
        "deposit_custody_cents": ledger.custody_cents,
    }
    if gross == 0:
        reasons.append("never_billed")
        return {
            **base,
            "band": "unrated",
            "risk_score": None,
            "components": None,
            "reasons": reasons,
            "expected_loss_cents": 0,
            "_score_exact": None,
        }

    arrears_points = Fraction(0)
    if oldest is not None:
        age_seconds = int((moment - oldest.created_at).total_seconds())
        arrears_points = 30 * min(Fraction(1), Fraction(age_seconds, 90 * SECONDS_PER_DAY))
    exposure_points = Fraction(0)
    if balance > 0:
        basis = credit_limit if credit_limit else net_billed
        exposure_points = (
            25 * min(Fraction(1), Fraction(balance, basis)) if basis > 0 else Fraction(25)
        )
    speed_points = 20 * (1 - Fraction(paid_within, gross))
    writeoff_points = 15 * min(Fraction(1), Fraction(4 * ledger.writeoff_cents, gross))
    overdue_points = 10 * min(Fraction(1), Fraction(2 * overdue_cents, gross))
    components = {
        "arrears_age": arrears_points,
        "exposure": exposure_points,
        "settlement_speed": speed_points,
        "writeoff_history": writeoff_points,
        "overdue_share": overdue_points,
    }
    score = sum(components.values(), Fraction(0))

    reasons += [
        name
        for name, present in (
            ("arrears_over_90", oldest_age_days is not None and oldest_age_days > 90),
            ("over_credit_limit", bool(credit_limit) and balance > credit_limit),
            ("slow_settlement", paid_within * 2 < gross),
            ("writeoffs_present", bool(ledger.writeoff_cents)),
            ("overdue_majority", overdue_cents * 2 > gross),
            ("balance_outstanding", balance > 0),
        )
        if present
    ]

    expected_loss = 0
    if balance > 0:
        exact = Fraction(balance) * score / 100
        expected_loss = int(exact + Fraction(1, 2))  # half-up, non-negative
    return {
        **base,
        "band": band(score),
        "risk_score": two_decimals(score),
        "components": {name: two_decimals(points) for name, points in components.items()},
        "reasons": reasons,
        "expected_loss_cents": expected_loss,
        "_score_exact": score,
    }
