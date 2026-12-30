"""Customer profitability from billed charges and recorded discounts.

The report is read-only and uses a half-open window
``[starts_at, ends_at)``. A charge belongs to the window in which it was
created, matching :func:`kitward.reports.revenue`, so the customer rows
reconcile cent-for-cent with that report's window total.

Money is exact integer cents. Positive charges are gross billed
revenue; negative charges are credits (for example a delivery reversal
or a damage credit). ``net_cents`` is therefore gross billed revenue
less credits, which is also the sum of every charge kind. Damage and
delivery are shown both gross and net, because a customer can generate
substantial damage or delivery charges and later receive some or all of
them back as credits.

Recorded discounts need separate treatment. Pricing-rule discounts are
already folded into a reservation's quoted rental total, and a discount
code's caller is responsible for folding its total into a booking.
Subtracting either amount from billed charges again would double-count
the concession. This report therefore surfaces
``recorded_discount_cents`` beside, not inside, the net identity:

- pricing-rule discounts recorded on ``reservation.created`` audit rows;
- discount-code applications recorded on ``discount_code.applied``
  audit rows.

Both are attributed to the window in which the discount was recorded,
which can differ from the window in which the resulting rental charge
is billed. Contract, seasonal and rate-card previews are not included:
they do not by themselves prove that a discounted booking was made.
Unreadable discount audit rows are counted and excluded rather than
guessed. Through the public API those rows are well formed; unreadable
rows can only arise from direct database writes.

Every registered customer appears, including blocked and inactive
customers with no activity in the window. Rows rank by net cents
descending, then gross billed revenue descending, then customer code,
so ties are deterministic. ``limit`` is applied after ranking; totals
always describe every customer before the limit.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import markers
from kitward.customer_profitability_cohort import charge_rows as _charge_rows
from kitward.customer_profitability_cohort import discounts as _discounts
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.errors import ValidationError
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import percent as _percent
from kitward.validation import require_code

Instant = datetime | str


def _moment(value: Instant, *, field: str) -> datetime:
    # Kept local: trend_support.moment probes utcoffset() unguarded and
    # crashes on a broken tzinfo instead of refusing typed.
    if isinstance(value, str) and "." in value:
        # parse_instant truncates fractional seconds; refuse them first
        # so the truncation can never move a window boundary.
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    return markers.stored_moment(value, field=field)


def customer_profitability(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Ranked customer profitability for charges created in the window.

    Instants may be aware datetimes or ISO-8601 text with an offset;
    fractional seconds are refused rather than truncated across a
    boundary. With ``customer_code`` only that customer is returned
    (an unknown code is ``customer_not_found``, never an empty row),
    while totals still describe every customer. ``limit`` caps the
    ranked rows returned. Read-only.
    """
    start, end = _ordered_window(starts_at, ends_at, _moment)
    checked_limit = _checked_limit(limit)
    wanted = None if customer_code is None else require_code(customer_code, field="customer_code")
    start_text, end_text = format_instant(start), format_instant(end)

    discounts, unreadable = _discounts(store, start_text, end_text)
    customers: list[dict[str, Any]] = []
    for row in _charge_rows(store, start_text, end_text):
        entry = discounts.get(int(row["customer_id"]), {})
        pricing_discount = int(entry.get("pricing_discount_cents", 0))
        code_discount = int(entry.get("discount_code_cents", 0))
        recorded_discount = pricing_discount + code_discount
        net = int(row["net_cents"])
        customers.append(
            {
                "customer_code": str(row["customer_code"]),
                "name": str(row["name"]),
                "blocked": bool(row["blocked"]),
                "rental_count": int(row["rental_count"]),
                "charge_count": int(row["charge_count"]),
                "rental_cents": int(row["rental_cents"]),
                "late_cents": int(row["late_cents"]),
                "cleaning_cents": int(row["cleaning_cents"]),
                "other_cents": int(row["other_cents"]),
                "damage_gross_cents": int(row["damage_gross_cents"]),
                "damage_credits_cents": int(row["damage_credits_cents"]),
                "damage_cents": int(row["damage_cents"]),
                "delivery_gross_cents": int(row["delivery_gross_cents"]),
                "delivery_credits_cents": int(row["delivery_credits_cents"]),
                "delivery_cents": int(row["delivery_cents"]),
                "gross_revenue_cents": int(row["gross_revenue_cents"]),
                "credits_cents": int(row["credits_cents"]),
                "net_cents": net,
                "pricing_discount_cents": pricing_discount,
                "discount_code_cents": code_discount,
                "recorded_discount_cents": recorded_discount,
                "discount_count": int(entry.get("discount_count", 0)),
                "unreadable_discount_records": int(entry.get("unreadable_discount_records", 0)),
                # Recorded concessions against the revenue they were
                # given on, reconstructed as net plus the concession.
                # Timing can separate the two, so this is a rate for
                # the window's records, not a margin on one booking.
                "recorded_discount_rate_percent": _percent(
                    recorded_discount, net + recorded_discount
                ),
            }
        )

    _require_known_code(
        customers,
        wanted,
        message=f"customer {wanted!r} does not exist",
        code="customer_not_found",
        key="customer_code",
    )

    total_net = sum(int(row["net_cents"]) for row in customers)
    for row in customers:
        row["net_share_percent"] = _percent(int(row["net_cents"]), total_net)

    ranked = sorted(
        customers,
        key=lambda row: (
            -int(row["net_cents"]),
            -int(row["gross_revenue_cents"]),
            str(row["customer_code"]),
        ),
    )
    for position, row in enumerate(ranked, start=1):
        row["rank"] = position

    totals = {
        "customer_count": len(customers),
        "active_customer_count": sum(1 for row in customers if row["charge_count"]),
        "rental_count": sum(int(row["rental_count"]) for row in customers),
        "charge_count": sum(int(row["charge_count"]) for row in customers),
        "rental_cents": sum(int(row["rental_cents"]) for row in customers),
        "late_cents": sum(int(row["late_cents"]) for row in customers),
        "cleaning_cents": sum(int(row["cleaning_cents"]) for row in customers),
        "other_cents": sum(int(row["other_cents"]) for row in customers),
        "damage_gross_cents": sum(int(row["damage_gross_cents"]) for row in customers),
        "damage_credits_cents": sum(int(row["damage_credits_cents"]) for row in customers),
        "damage_cents": sum(int(row["damage_cents"]) for row in customers),
        "delivery_gross_cents": sum(int(row["delivery_gross_cents"]) for row in customers),
        "delivery_credits_cents": sum(int(row["delivery_credits_cents"]) for row in customers),
        "delivery_cents": sum(int(row["delivery_cents"]) for row in customers),
        "gross_revenue_cents": sum(int(row["gross_revenue_cents"]) for row in customers),
        "credits_cents": sum(int(row["credits_cents"]) for row in customers),
        "net_cents": total_net,
        "pricing_discount_cents": sum(int(row["pricing_discount_cents"]) for row in customers),
        "discount_code_cents": sum(int(row["discount_code_cents"]) for row in customers),
        "recorded_discount_cents": sum(int(row["recorded_discount_cents"]) for row in customers),
        "discount_count": sum(int(row["discount_count"]) for row in customers),
        "unreadable_discount_records": unreadable,
    }

    selected = ranked
    if wanted is not None:
        selected = [row for row in ranked if row["customer_code"] == wanted]
    truncated = False
    if checked_limit is not None and len(selected) > checked_limit:
        selected = selected[:checked_limit]
        truncated = True
    return {
        "starts_at": start_text,
        "ends_at": end_text,
        "customers": selected,
        "customer_count": len(selected),
        "truncated": truncated,
        "totals": totals,
    }


profitability_rows = _customer_rows_fn("net_cents", "customer_profitability")
