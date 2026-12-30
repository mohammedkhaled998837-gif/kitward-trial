"""Customer churn-risk scoring from cadence, decline and friction.

Where :mod:`kitward.customer_churn` measures who has already gone
quiet against fixed recency thresholds, this report scores who is
*drifting* that way, so a fading customer surfaces before the churn
band trips. The score is 0-100 from six exact components shown
beside the total; bands and ranking use the exact fraction,
presented half-up at two decimals: **recency (40)**, time since the
last completed return over the customer's median return gap, capped
at three times the gap (fewer than two completed rentals has no
measurable cadence, so the comparison window stands in and
``cadence_basis`` says so; a rental out or a confirmed future
booking proves engagement, so recency earns nothing then);
**frequency decline (20)** and **spend decline (15)**, the lost
share of completed returns / net charges in the trailing
``window_days`` against the equal window before it (no positive
prior window, no points); **friction (10)**, late/damage/cleaning
charges as a share of gross billed, full at half (credits net
inside their kind); **balance pressure (10)**, money still owed
over lifetime net spend (deposit custody is never settlement);
**engagement gap (5)**, nothing out and nothing confirmed ahead
(blocked is flagged, not scored: it is the operator's act).

Bands: ``critical`` at 75, ``high`` at 55, ``elevated`` at 35,
``watch`` at 15, otherwise ``low``. No completed rental is
``unrated`` with a ``None`` score -- never acquired is not about to
leave. Customers registered after ``as_of`` are excluded and
counted. ``value_at_risk_cents`` weights trailing-365-day net spend
by the exact score; non-positive trailing spend risks nothing.
Everything is judged at ``as_of``; the report is read-only.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_churn_risk_history import history as _history
from kitward.customer_churn_risk_history import return_instants as _return_instants
from kitward.customer_churn_risk_scoring import BANDS as _BANDS
from kitward.customer_churn_risk_scoring import row as _row
from kitward.customer_churn_risk_scoring import two_decimals as _two_decimals
from kitward.customer_segments_support import aware_evaluation_instant as _evaluation_instant
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.validation import require_code

Instant = datetime | str

__all__ = ["Instant", "churn_risk_report", "churn_risk_rows", "customer_churn_risk"]


def _checked_int(value: int, *, field: str, low: int, high: int) -> int:
    """Hand-checked bounds; absurd values are never rendered."""
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be between {low} and {high}", code="bad_int")
    return value


def churn_risk_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    window_days: int = 90,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only churn-risk scores for every customer at ``as_of``.

    Customers rank worst first (exact score, then trailing spend,
    then code) with unrated customers last; ``limit`` caps that list
    only, while totals and the watchlist cover everyone. The
    watchlist repeats ``critical`` and ``high`` customers in rank
    order with contact details. ``window_days`` (7-365) is the
    decline-comparison window and the cadence fallback; ``limit``
    is 1-1000. Absurd values are refused ``bad_int`` without being
    rendered; fractional or offset-less ``as_of`` is ``bad_time``.
    """
    window = _checked_int(window_days, field="window_days", low=7, high=365)
    cap = None if limit is None else _checked_int(limit, field="limit", low=1, high=1000)
    moment = _evaluation_instant(as_of)
    history, excluded = _history(store, moment, window)
    returns = _return_instants(store, format_instant(moment))
    rows = [
        _row(row, returns.get(str(row["customer_code"]), []), moment, window) for row in history
    ]
    rated = [row for row in rows if row["_score_exact"] is not None]
    rated.sort(
        key=lambda r: (
            -r["_score_exact"],
            -int(r["spend_trailing_365_cents"]),
            str(r["customer_code"]),
        )
    )
    unrated = sorted(
        (row for row in rows if row["_score_exact"] is None), key=lambda r: str(r["customer_code"])
    )
    ranked = rated + unrated
    for position, row in enumerate(rated, start=1):
        row["rank"] = position
    for row in unrated:
        row["rank"] = None

    counts = {band: sum(1 for row in rows if row["band"] == band) for band in _BANDS}
    scores = sorted(row["_score_exact"] for row in rated)
    average = sum(scores, Fraction(0)) / len(scores) if scores else None
    median = None
    if scores:
        middle = len(scores) // 2
        median = scores[middle] if len(scores) % 2 else (scores[middle - 1] + scores[middle]) / 2
    watchlist = [
        {
            "rank": row["rank"],
            "customer_code": row["customer_code"],
            "name": row["name"],
            "contact": row["contact"],
            "blocked": row["blocked"],
            "band": row["band"],
            "risk_score": row["risk_score"],
            "last_returned_at": row["last_returned_at"],
            "recency_days": row["recency_days"],
            "spend_trailing_365_cents": row["spend_trailing_365_cents"],
            "value_at_risk_cents": row["value_at_risk_cents"],
            "reasons": row["reasons"],
        }
        for row in rated
        if row["band"] in ("critical", "high")
    ]
    customers = ranked if cap is None else ranked[:cap]
    for row in ranked:
        del row["_score_exact"]
    return {
        "as_of": format_instant(moment),
        "window_days": window,
        "customers": customers,
        "watchlist": watchlist,
        "totals": {
            "customer_count": len(rows),
            "rated_count": len(rated),
            "unrated_count": len(unrated),
            "excluded_not_registered_count": excluded,
            "band_counts": counts,
            "average_score": _two_decimals(average) if average is not None else None,
            "median_score": _two_decimals(median) if median is not None else None,
            "spend_trailing_365_cents": sum(int(row["spend_trailing_365_cents"]) for row in rated),
            "value_at_risk_cents": sum(int(row["value_at_risk_cents"]) for row in rated),
            "watchlist_count": len(watchlist),
            "watchlist_value_at_risk_cents": sum(
                int(entry["value_at_risk_cents"]) for entry in watchlist
            ),
        },
    }


def customer_churn_risk(
    store: Store, customer_code: str, *, as_of: Instant | None = None, window_days: int = 90
) -> dict[str, Any]:
    """One customer's risk score, keeping its fleet rank.

    Unknown codes are ``customer_not_found`` and a customer
    registered after ``as_of`` is ``bad_time``; neither reads as an
    unrated customer.
    """
    code = require_code(customer_code, field="customer code")
    moment = _evaluation_instant(as_of)
    found = store.fetch_one("SELECT created_at FROM customers WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")
    if str(found["created_at"]) > format_instant(moment):
        raise ValidationError(f"customer {code!r} was not registered at as_of", code="bad_time")
    report = churn_risk_report(store, as_of=moment, window_days=window_days)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], "window_days": report["window_days"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


churn_risk_rows = _customer_rows_fn(
    "band",
    "churn_risk_report",
    "rank customer_code name blocked band risk_score completed_rentals "
    "last_returned_at recency_days overdue_ratio spend_trailing_365_cents "
    "balance_cents value_at_risk_cents",
)
