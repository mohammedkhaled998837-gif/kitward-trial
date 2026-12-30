"""Per-customer lifetime entry shaping and exact presentation figures."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.timeparse import parse_instant
from kitward.trend_support import percent as percent

YEAR_SECONDS = 365 * 86_400


def rounded_cents(value: Fraction) -> int:
    """An exact fraction of cents rounded to whole cents, half away."""
    sign = -1 if value < 0 else 1
    magnitude = abs(value)
    return sign * ((2 * magnitude.numerator + magnitude.denominator) // (2 * magnitude.denominator))


def growth_percent(trailing: int, prior: int) -> float | None:
    if prior == 0:
        return None
    scaled = rounded_cents(Fraction((trailing - prior) * 100, abs(prior)) * 100)
    return scaled / 100


def average_cents(total: int, count: int) -> int | None:
    return None if count <= 0 else rounded_cents(Fraction(total, count))


def value_band(net: int, total_net: int, rental_count: int) -> str:
    if rental_count == 0:
        return "never_rented"
    if net < 0:
        return "negative_value"
    if net == 0:
        return "zero_value"
    if total_net <= 0:
        return "unranked_value"
    share = Fraction(net, total_net)
    if share >= Fraction(1, 10):
        return "champion"
    if share >= Fraction(1, 20):
        return "core"
    if share >= Fraction(1, 100):
        return "regular"
    return "occasional"


def build_customer(row: dict[str, Any], as_of: datetime, total_net: int) -> dict[str, Any]:
    net = int(row["net_cents"])
    trailing = int(row["trailing_net_cents"])
    prior = int(row["prior_net_cents"])
    payments = int(row["payments_cents"])
    ordinary_refunds = int(row["ordinary_refunds_cents"])
    writeoffs = int(row["writeoff_cents"])
    cash_collected = payments - ordinary_refunds
    settlement = cash_collected + writeoffs
    rental_count = int(row["rental_count"])
    completed = int(row["completed_rentals"])
    first_checkout = row["first_checkout_at"]
    last_returned = row["last_returned_at"]
    tenure_seconds: int | None = None
    annualized: int | None = None
    if first_checkout is not None:
        tenure_seconds = int(
            (as_of - parse_instant(str(first_checkout), field="first_checkout_at")).total_seconds()
        )
        if tenure_seconds > 0:
            annualized = rounded_cents(Fraction(net * YEAR_SECONDS, tenure_seconds))
    recency_days: int | None = None
    if last_returned is not None:
        recency_seconds = int(
            (as_of - parse_instant(str(last_returned), field="last_returned_at")).total_seconds()
        )
        recency_days = recency_seconds // 86_400
    retained = int(row["trailing_checkouts"]) > 0 or int(row["rentals_out"]) > 0
    return {
        "customer_code": str(row["customer_code"]),
        "name": str(row["name"]),
        "contact": str(row["contact"]),
        "blocked": bool(row["blocked"]),
        "credit_limit_cents": int(row["credit_limit_cents"]),
        "registered_at": str(row["registered_at"]),
        "rental_count": rental_count,
        "completed_rentals": completed,
        "rentals_out": int(row["rentals_out"]),
        "charged_rental_count": int(row["charged_rental_count"]),
        "charge_count": int(row["charge_count"]),
        "first_checkout_at": first_checkout,
        "last_checkout_at": row["last_checkout_at"],
        "last_returned_at": last_returned,
        "tenure_seconds": tenure_seconds,
        "recency_days": recency_days,
        "retained_trailing_365_days": retained if rental_count else False,
        "gross_cents": int(row["gross_cents"]),
        "credits_cents": int(row["credits_cents"]),
        "historical_value_cents": net,
        "rental_cents": int(row["rental_cents"]),
        "late_cents": int(row["late_cents"]),
        "damage_cents": int(row["damage_cents"]),
        "cleaning_cents": int(row["cleaning_cents"]),
        "delivery_cents": int(row["delivery_cents"]),
        "other_cents": int(row["other_cents"]),
        "value_share_percent": percent(net, total_net),
        "value_band": value_band(net, total_net, rental_count),
        "average_value_per_rental_cents": average_cents(net, rental_count),
        "average_value_per_completed_rental_cents": average_cents(net, completed),
        "annualized_historical_value_cents": annualized,
        "trailing_365_days_cents": trailing,
        "prior_365_days_cents": prior,
        "growth_percent": growth_percent(trailing, prior),
        "monthly_run_rate_cents": rounded_cents(Fraction(trailing, 12)),
        "projected_next_365_days_cents": trailing,
        "projected_total_value_cents": net + trailing,
        "payments_cents": payments,
        "ordinary_refunds_cents": ordinary_refunds,
        "cash_collected_cents": cash_collected,
        "writeoff_cents": writeoffs,
        "settlement_cents": settlement,
        "balance_cents": net - settlement,
        "collection_percent": percent(cash_collected, net),
        "settlement_percent": percent(settlement, net),
        "deposit_held_cents": int(row["deposit_held_cents"]),
        "deposit_payments_cents": int(row["deposit_payments_cents"]),
        "deposit_refunds_cents": int(row["deposit_refunds_cents"]),
        "deposit_custody_cents": int(row["deposit_held_cents"]) - int(row["deposit_refunds_cents"]),
    }
