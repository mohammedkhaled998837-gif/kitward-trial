"""Payment behaviour: how customers actually pay, over a window.

Read-only; the cohort is payment rows recorded in the half-open
window ``[starts_at, ends_at)`` on ``payments.created_at``. Every
registered customer appears, zero-filled; ranking is by amount
paid, then code.

Events keep the ledger's distinctions: ``payment`` is money in,
an ordinary ``refund`` is money back out, a ``writeoff`` settles
debt without cash and never enters cash figures, and ``deposit``
rows plus deposit refunds (the ``deposit refund`` note marker,
case-insensitive) are custody movements beside settlement money,
never netted into it. ``net_cash_cents`` crossed the till;
``net_settlement_cents`` is debt the window's events settled.

Behaviour is described, not scored: size distribution, method mix
(trimmed, case-folded, blank reads ``unspecified``), tied versus
untied payments, instalment rentals, cadence, weekday pattern and
deposit-refund lag after return (unmeasured when no returned
rental stands behind the refund, never invented). Bands describe
cadence: ``no_payments``, ``one_off``, ``occasional`` (two),
``regular`` (three or more, median gap at most 45 days),
``sporadic`` (three or more, wider). Percentages and means are two
decimals half-up, ``None`` over zero; money is exact cents.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from itertools import pairwise
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.payment_behaviour_data import _classify as _classify
from kitward.payment_behaviour_data import _load
from kitward.payment_behaviour_support import BANDS as _BANDS
from kitward.payment_behaviour_support import BUCKETS as _BUCKETS
from kitward.payment_behaviour_support import DAY as _DAY
from kitward.payment_behaviour_support import Instant
from kitward.payment_behaviour_support import band as _band
from kitward.payment_behaviour_support import checked_limit as _checked_limit
from kitward.payment_behaviour_support import lag_summary as _lag_summary
from kitward.payment_behaviour_support import mean as _mean
from kitward.payment_behaviour_support import median_days as _median_days
from kitward.payment_behaviour_support import methods as _methods
from kitward.payment_behaviour_support import months as _months
from kitward.payment_behaviour_support import percent as _percent
from kitward.payment_behaviour_support import weekday_rows as _weekday_rows
from kitward.payment_behaviour_support import window as _window
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import median_values as _median
from kitward.validation import require_code

__all__ = [
    "Instant",
    "customer_payment_behaviour",
    "payment_behaviour_report",
    "payment_behaviour_rows",
]


def _customer_row(customer: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    payments = [event for event in events if event["class"] == "payment"]
    amounts = [int(event["amount_cents"]) for event in payments]
    paid = sum(amounts)
    refunds = [event for event in events if event["class"] == "refund"]
    writeoffs = [event for event in events if event["class"] == "writeoff"]
    deposits_in = [event for event in events if event["class"] == "deposit_received"]
    deposits_out = [event for event in events if event["class"] == "deposit_refund"]
    refunded = sum(int(event["amount_cents"]) for event in refunds)
    written_off = sum(int(event["amount_cents"]) for event in writeoffs)
    deposit_received = sum(int(event["amount_cents"]) for event in deposits_in)
    deposit_refunded = sum(int(event["amount_cents"]) for event in deposits_out)

    instants = [event["instant"] for event in payments]
    gaps = [int((later - earlier).total_seconds()) for earlier, later in pairwise(instants)]
    median_gap = _median_days(gaps)
    active_months = len({instant.strftime("%Y-%m") for instant in instants})
    weekday_counts = Counter(instant.weekday() for instant in instants)
    weekend = weekday_counts[5] + weekday_counts[6]

    tied = [event for event in payments if event["rental_id"] is not None]
    per_rental = Counter(int(event["rental_id"]) for event in tied)
    instalments = sum(1 for count in per_rental.values() if count >= 2)

    buckets = []
    for name, low, high in _BUCKETS:
        inside = [amount for amount in amounts if amount >= low and (high is None or amount < high)]
        buckets.append(
            {
                "bucket": name,
                "count": len(inside),
                "cents": sum(inside),
                "share_percent": _percent(len(inside), len(amounts)),
            }
        )
    lag_summary, mean_lag = _lag_summary(deposits_out)

    reasons: list[str] = []
    if writeoffs:
        reasons.append("uses_writeoffs")
    if refunds:
        reasons.append("refunded")
    if len(tied) < len(payments):
        reasons.append("untied_payments")
    if instalments:
        reasons.append("instalment_payer")
    if len(payments) >= 2 and weekend * 2 >= len(payments):
        reasons.append("weekend_payer")
    if mean_lag is not None and mean_lag > 14 * _DAY:
        reasons.append("slow_deposit_refund")
    if customer["blocked"]:
        reasons.append("blocked")

    return {
        "customer_code": customer["code"],
        "customer_name": customer["name"],
        "contact": customer["contact"],
        "blocked": bool(customer["blocked"]),
        "band": _band(len(payments), median_gap),
        "reasons": reasons,
        "payment_count": len(payments),
        "paid_cents": paid,
        "mean_payment_cents": _mean(paid, len(amounts)),
        "median_payment_cents": _median(amounts),
        "smallest_payment_cents": min(amounts) if amounts else None,
        "largest_payment_cents": max(amounts) if amounts else None,
        "size_buckets": buckets,
        "methods": _methods(payments, paid),
        "tied_payment_count": len(tied),
        "tied_cents": sum(int(event["amount_cents"]) for event in tied),
        "untied_payment_count": len(payments) - len(tied),
        "untied_cents": paid - sum(int(event["amount_cents"]) for event in tied),
        "rentals_paid": len(per_rental),
        "instalment_rentals": instalments,
        "max_payments_on_one_rental": max(per_rental.values(), default=0),
        "first_payment_at": format_instant(instants[0]) if instants else None,
        "last_payment_at": format_instant(instants[-1]) if instants else None,
        "mean_gap_days": _mean(sum(gaps), len(gaps) * _DAY) if gaps else None,
        "median_gap_days": median_gap,
        "active_months": active_months,
        "payments_per_active_month": _mean(len(payments), active_months),
        "by_weekday": _weekday_rows(weekday_counts),
        "weekend_share_percent": _percent(weekend, len(payments)),
        "refund_count": len(refunds),
        "refunded_cents": refunded,
        "writeoff_count": len(writeoffs),
        "writeoff_cents": written_off,
        "deposit_received_count": len(deposits_in),
        "deposit_received_cents": deposit_received,
        "deposit_refund_count": len(deposits_out),
        "deposit_refunded_cents": deposit_refunded,
        "deposit_refund_lag": lag_summary,
        "net_cash_cents": paid + deposit_received - refunded - deposit_refunded,
        "net_settlement_cents": paid - refunded + written_off,
    }


def payment_behaviour_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only payment behaviour for the half-open window.

    ``customer_code`` restricts the list (and totals) to that
    customer; unknown is ``customer_not_found``. ``limit`` caps the
    ranked list after ranking; totals cover every selected customer.
    """
    start, end = _window(starts_at, ends_at)
    checked_limit = _checked_limit(limit)
    months = _months(start, end)
    customers, grouped = _load(store, start, end)
    if customer_code is not None:
        code = require_code(customer_code, field="customer_code")
        customers = [row for row in customers if row["code"] == code]
        if not customers:
            raise NotFoundError(f"customer {code} not found", code="customer_not_found")

    rows = [_customer_row(row, grouped.get(int(row["id"]), [])) for row in customers]
    rows.sort(key=lambda row: (-int(row["paid_cents"]), str(row["customer_code"])))
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank

    selected_ids = {int(row["id"]) for row in customers}
    events = [
        event
        for customer_id, own in grouped.items()
        if customer_id in selected_ids
        for event in own
    ]
    payments = [event for event in events if event["class"] == "payment"]
    amounts = [int(event["amount_cents"]) for event in payments]
    paid = sum(amounts)

    def class_total(name: str) -> tuple[int, int]:
        own = [event for event in events if event["class"] == name]
        return len(own), sum(int(event["amount_cents"]) for event in own)

    refund_count, refunded = class_total("refund")
    writeoff_count, written_off = class_total("writeoff")
    deposit_in_count, deposit_received = class_total("deposit_received")
    deposit_out_count, deposit_refunded = class_total("deposit_refund")

    weekday_counts = Counter(event["instant"].weekday() for event in payments)
    weekend = weekday_counts[5] + weekday_counts[6]
    lag_summary, _mean_lag = _lag_summary(events)

    by_month = []
    for label, month_start, month_end in months:
        own = [event for event in events if month_start <= event["instant"] < month_end]

        def month_total(name: str, own: list[dict[str, Any]] = own) -> int:
            return sum(int(event["amount_cents"]) for event in own if event["class"] == name)

        month_paid = month_total("payment")
        by_month.append(
            {
                "month": label,
                "starts_at": format_instant(month_start),
                "ends_at": format_instant(month_end),
                "payment_count": sum(1 for event in own if event["class"] == "payment"),
                "paid_cents": month_paid,
                "refunded_cents": month_total("refund"),
                "writeoff_cents": month_total("writeoff"),
                "deposit_received_cents": month_total("deposit_received"),
                "deposit_refunded_cents": month_total("deposit_refund"),
                "net_cash_cents": month_paid
                + month_total("deposit_received")
                - month_total("refund")
                - month_total("deposit_refund"),
            }
        )

    band_counts = Counter(str(row["band"]) for row in rows)
    totals = {
        "customer_count": len(rows),
        "customers_with_payments": sum(1 for row in rows if row["payment_count"]),
        "payment_count": len(payments),
        "paid_cents": paid,
        "mean_payment_cents": _mean(paid, len(amounts)),
        "median_payment_cents": _median(amounts),
        "refund_count": refund_count,
        "refunded_cents": refunded,
        "writeoff_count": writeoff_count,
        "writeoff_cents": written_off,
        "deposit_received_count": deposit_in_count,
        "deposit_received_cents": deposit_received,
        "deposit_refund_count": deposit_out_count,
        "deposit_refunded_cents": deposit_refunded,
        "net_cash_cents": paid + deposit_received - refunded - deposit_refunded,
        "net_settlement_cents": paid - refunded + written_off,
        "weekend_share_percent": _percent(weekend, len(payments)),
        "deposit_refund_lag": lag_summary,
    }
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "customers": rows[:checked_limit] if checked_limit is not None else rows,
        "totals": totals,
        "by_band": [{"band": band, "count": band_counts[band]} for band in _BANDS],
        "by_method": _methods(payments, paid),
        "by_weekday": _weekday_rows(weekday_counts),
        "by_month": by_month,
    }


def customer_payment_behaviour(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's row with fleet rank; unknown is
    ``customer_not_found``, quiet is an honest zero row."""
    code = require_code(customer_code, field="customer_code")
    report = payment_behaviour_report(store, starts_at, ends_at)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {
                "starts_at": report["starts_at"],
                "ends_at": report["ends_at"],
                "customer": row,
            }
    raise NotFoundError(f"customer {code} not found", code="customer_not_found")


def payment_behaviour_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the ranked customers for CSV/table rendering."""
    customers = report.get("customers") if isinstance(report, Mapping) else None
    if not isinstance(customers, list) or any(
        not isinstance(row, Mapping) or "customer_code" not in row for row in customers
    ):
        raise ValidationError("report is not a payment behaviour report", code="bad_report")
    return [
        {
            "rank": row["rank"],
            "customer_code": row["customer_code"],
            "band": row["band"],
            "payment_count": row["payment_count"],
            "paid_cents": row["paid_cents"],
            "mean_payment_cents": row["mean_payment_cents"],
            "median_payment_cents": row["median_payment_cents"],
            "median_gap_days": row["median_gap_days"],
            "weekend_share_percent": row["weekend_share_percent"],
            "refunded_cents": row["refunded_cents"],
            "writeoff_cents": row["writeoff_cents"],
            "deposit_refunded_cents": row["deposit_refunded_cents"],
            "net_cash_cents": row["net_cash_cents"],
            "net_settlement_cents": row["net_settlement_cents"],
            "reasons": ",".join(row["reasons"]),
        }
        for row in customers
    ]
