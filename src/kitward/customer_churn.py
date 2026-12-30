"""Customer churn and at-risk reporting from rental recency.

Churn here is measured, not modelled: a customer is judged by how long
it has been since their last completed rental came back, against two
caller-chosen thresholds. With the defaults, a customer whose last
return was at least 90 whole days before ``as_of`` is ``at_risk`` and
at least 180 whole days is ``churned``; anything more recent is
``active``. The boundaries are inclusive on the worse side, so a
return exactly ``at_risk_days`` ago is already at risk.

Two states override recency because the customer is demonstrably still
engaged: a rental currently out (checked out at or before ``as_of``
and not returned by then, including a return recorded after
``as_of``) and a confirmed booking starting after ``as_of`` both read
as ``active`` however old the last return is. Draft, cancelled and
expired reservations prove nothing and never rescue a customer. A
customer with no completed rental, nothing out and nothing booked is
``never_rented`` rather than churned: they were never acquired, and
folding them into churn would flatter the rate. The churn and at-risk
rates therefore divide by customers with at least one completed
rental, and read ``None`` when there are none.

Recency alone cannot tell a monthly hirer who is three months late
from an annual hirer who is early, so each row also carries the
median gap between the customer's completed returns and
``overdue_ratio``: recency seconds over that median, exact to two
decimals. A ratio of 2 means twice the usual gap has passed with no
return. Fewer than two completed rentals (or a zero median from
same-instant returns) gives ``None`` rather than an invented cadence.
Completed returns in the trailing ``at_risk_days`` window are counted
against the equal window before it, so a fading customer is visible
before the recency threshold trips.

Spend is the net of every charge kind recorded at or before
``as_of`` on rentals checked out by then, exactly as loyalty tiers
measure it: damage credits reduce it, deposit custody and payments
never count. ``at_risk_spend_cents`` and ``churned_spend_cents`` are
the lifetime value sitting in each band. Everything is judged at
``as_of``, so re-running for a past instant reproduces that instant's
bands; charges and returns after it are invisible. The report is
read-only and writes nothing; winning a customer back stays the
caller's decision.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_churn_entry import band as _band
from kitward.customer_churn_entry import row as _row
from kitward.customer_churn_entry import two_decimals as _two_decimals
from kitward.customer_churn_risk_history import return_instants as _return_instants
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_segments_support import evaluation_instant as _evaluation_instant
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code, require_int

Instant = datetime | str

__all__ = ["Instant", "churn_report", "churn_rows", "customer_churn"]

_STATUSES = ("active", "at_risk", "churned", "never_rented")


def _thresholds(at_risk_days: int, churned_days: int) -> tuple[int, int]:
    at_risk = require_int(at_risk_days, field="at_risk_days", minimum=1, maximum=3650)
    churned = require_int(churned_days, field="churned_days", minimum=1, maximum=3650)
    if churned <= at_risk:
        raise ValidationError(
            f"churned_days ({churned}) must exceed at_risk_days ({at_risk})",
            code="bad_threshold",
        )
    return at_risk, churned


def _rate(part: int, total: int) -> float | None:
    if total <= 0:
        return None
    return _two_decimals(Fraction(part * 100, total))


def _history(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Per-customer aggregates at an instant, one set-based query."""
    return store.fetch_all(
        "SELECT c.code AS customer_code, c.name AS name, c.contact AS contact, "
        "c.blocked AS blocked, c.created_at AS registered_at, "
        "COUNT(DISTINCT CASE WHEN r.returned_at IS NOT NULL AND r.returned_at <= ? "
        "THEN r.id END) AS completed_rentals, "
        "MIN(r.checked_out_at) AS first_rental_at, "
        "MAX(r.checked_out_at) AS last_checkout_at, "
        "MAX(CASE WHEN r.returned_at <= ? THEN r.returned_at END) AS last_returned_at, "
        "COALESCE(SUM(CASE WHEN ch.created_at <= ? THEN ch.amount_cents END), 0) "
        "AS spend_cents, "
        "(SELECT COUNT(*) FROM rentals out_r "
        "JOIN reservations out_res ON out_res.id = out_r.reservation_id "
        "WHERE out_res.customer_id = c.id AND out_r.checked_out_at <= ? "
        "AND (out_r.returned_at IS NULL OR out_r.returned_at > ?)) AS rentals_out, "
        "(SELECT COUNT(*) FROM reservations up "
        "WHERE up.customer_id = c.id AND up.status = 'confirmed' "
        "AND up.starts_at > ?) AS upcoming_bookings, "
        "(SELECT MIN(up.starts_at) FROM reservations up "
        "WHERE up.customer_id = c.id AND up.status = 'confirmed' "
        "AND up.starts_at > ?) AS next_booking_at "
        "FROM customers c "
        "LEFT JOIN reservations res ON res.customer_id = c.id "
        "LEFT JOIN rentals r ON r.reservation_id = res.id AND r.checked_out_at <= ? "
        "LEFT JOIN charges ch ON ch.rental_id = r.id "
        "GROUP BY c.id ORDER BY c.code",
        (as_of_text,) * 8,
    )


def churn_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    at_risk_days: int = 90,
    churned_days: int = 180,
) -> dict[str, Any]:
    """Read-only churn bands for every customer at ``as_of``.

    Every registered customer appears in code order, blocked included.
    ``at_risk`` and ``churned`` repeat those bands longest-absent
    first with contact details, ready to work through. Rates divide by
    customers with a completed rental (see the module docstring) and
    are ``None`` when there are none. ``as_of`` is an aware datetime
    or ISO-8601 text with an explicit offset; fractional seconds are
    refused (``bad_time``) rather than truncated across a band.
    """
    at_risk, churned = _thresholds(at_risk_days, churned_days)
    moment = _evaluation_instant(as_of)
    as_of_text = format_instant(moment)
    returns = _return_instants(store, as_of_text)
    rows = [
        _row(history, returns.get(str(history["customer_code"]), []), moment, at_risk, churned)
        for history in _history(store, as_of_text)
    ]
    counts = {status: sum(1 for row in rows if row["status"] == status) for status in _STATUSES}
    spend = {
        status: sum(int(row["spend_cents"]) for row in rows if row["status"] == status)
        for status in _STATUSES
    }
    with_history = sum(1 for row in rows if int(row["completed_rentals"]) > 0)
    return {
        "as_of": as_of_text,
        "at_risk_days": at_risk,
        "churned_days": churned,
        "customers": rows,
        "at_risk": _band(rows, "at_risk"),
        "churned": _band(rows, "churned"),
        "totals": {
            "customer_count": len(rows),
            "customers_with_history": with_history,
            "active_count": counts["active"],
            "at_risk_count": counts["at_risk"],
            "churned_count": counts["churned"],
            "never_rented_count": counts["never_rented"],
            "churn_rate_percent": _rate(counts["churned"], with_history),
            "at_risk_rate_percent": _rate(counts["at_risk"], with_history),
            "completed_rentals": sum(int(row["completed_rentals"]) for row in rows),
            "rentals_out": sum(int(row["rentals_out"]) for row in rows),
            "spend_cents": sum(spend.values()),
            "active_spend_cents": spend["active"],
            "at_risk_spend_cents": spend["at_risk"],
            "churned_spend_cents": spend["churned"],
            "never_rented_spend_cents": spend["never_rented"],
        },
    }


def customer_churn(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
    at_risk_days: int = 90,
    churned_days: int = 180,
) -> dict[str, Any]:
    """One customer's churn band; unknown customers are refused.

    A mistyped code must not read as a never-rented customer, so it is
    ``customer_not_found`` rather than an empty row.
    """
    code = require_code(customer_code, field="customer code")
    report = churn_report(store, as_of=as_of, at_risk_days=at_risk_days, churned_days=churned_days)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


churn_rows = _customer_rows_fn(
    "status",
    "churn_report",
    "customer_code name blocked status completed_rentals rentals_out "
    "upcoming_bookings last_returned_at recency_days median_gap_days overdue_ratio "
    "spend_cents",
)
