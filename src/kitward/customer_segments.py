"""Customer segmentation by recency, frequency and monetary value.

RFM segmentation ranks every customer who has completed at least one
rental against the rest of that rated population on three measured
axes, each scored 1 (weakest) to 5 (strongest):

- recency: whole days since the last completed return, fewer is
  stronger;
- frequency: completed rentals at or before ``as_of``, more is
  stronger;
- monetary: net charges of every kind recorded at or before
  ``as_of`` on rentals checked out by then, exactly as churn and
  loyalty tiers measure spend, so damage credits reduce it and
  deposit custody and payments never count. More is stronger, and a
  negative monetary value simply ranks last rather than being
  clamped to zero.

Scores are relative, never absolute: a customer's position is the
count of rated customers strictly worse on that axis plus half the
tied group, scaled onto 1-5 by exact fraction arithmetic. Tied
customers therefore share a score, a population where everyone is
identical scores 3 on every axis (nobody stands out in either
direction), and a lone rated customer also scores 3 because there is
nobody to rank against. The same customer can change segment when
the population around them changes; that is the point of the method,
and the raw recency, frequency and monetary figures ride beside the
scores so the ranking can always be audited.

The segment name comes from the recency and frequency scores:

- ``champions``: recent and frequent (R>=4, F>=4);
- ``loyal``: frequent but cooling (R=3, F>=4);
- ``potential_loyalists``: recent, building frequency (R>=4, F 2-3);
- ``new_customers``: recent, first completed rental only (R>=4, F=1);
- ``need_attention``: middling on both (R=3, F=3);
- ``promising``: middling recency, low frequency (R=3, F<=2);
- ``at_risk``: stale but once frequent (R<=2, F>=3);
- ``cant_lose``: the valuable slice of at-risk (R=1, F>=4, M>=4);
- ``about_to_sleep``: stale and infrequent (R=2, F<=2);
- ``lost``: stalest and infrequent (R=1, F<=2).

Monetary value otherwise rides as a ``high_value`` flag (M>=4) and in
each segment's money totals, rather than multiplying segment names.
A customer with no completed rental by ``as_of`` is ``never_rented``
with no scores: a rental still out or a confirmed booking proves
engagement for churn purposes, but there is no completed transaction
to rank, and inventing scores would flatter the segments. Blocked
customers are rated and flagged like everyone else; whether to court
a segment stays the caller's decision. Everything is judged at
``as_of``, so a past instant reproduces that day's segments. The
report is read-only and writes nothing.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.customer_segments_support import SECONDS_PER_DAY as _SECONDS_PER_DAY
from kitward.customer_segments_support import SEGMENTS as _SEGMENTS
from kitward.customer_segments_support import Instant
from kitward.customer_segments_support import checked_limit as _checked_limit
from kitward.customer_segments_support import customer_rows_fn as _customer_rows_fn
from kitward.customer_segments_support import evaluation_instant as _evaluation_instant
from kitward.customer_segments_support import percent as _percent
from kitward.customer_segments_support import scores as _scores
from kitward.customer_segments_support import segment as _segment
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import rounded as _two_decimals
from kitward.validation import require_code

__all__ = [
    "Instant",
    "customer_segment",
    "segment_report",
    "segment_rows",
]


def _history(store: Store, as_of_text: str) -> list[dict[str, Any]]:
    """Per-customer RFM inputs at an instant, one set-based query."""
    return store.fetch_all(
        "SELECT c.code AS customer_code, c.name AS name, c.contact AS contact, "
        "c.blocked AS blocked, "
        "COUNT(DISTINCT CASE WHEN r.returned_at IS NOT NULL AND r.returned_at <= ? "
        "THEN r.id END) AS completed_rentals, "
        "MAX(CASE WHEN r.returned_at <= ? THEN r.returned_at END) AS last_returned_at, "
        "COALESCE(SUM(CASE WHEN ch.created_at <= ? THEN ch.amount_cents END), 0) "
        "AS monetary_cents "
        "FROM customers c "
        "LEFT JOIN reservations res ON res.customer_id = c.id "
        "LEFT JOIN rentals r ON r.reservation_id = res.id AND r.checked_out_at <= ? "
        "LEFT JOIN charges ch ON ch.rental_id = r.id "
        "GROUP BY c.id ORDER BY c.code",
        (as_of_text,) * 4,
    )


def _rows(history: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    rated = [row for row in history if int(row["completed_rentals"]) > 0]
    recency_days = [
        int(
            (
                moment - parse_instant(str(row["last_returned_at"]), field="returned_at")
            ).total_seconds()
        )
        // _SECONDS_PER_DAY
        for row in rated
    ]
    recency_scores = _scores(recency_days, lower_is_stronger=True) if rated else []
    frequency_scores = (
        _scores([int(row["completed_rentals"]) for row in rated], lower_is_stronger=False)
        if rated
        else []
    )
    monetary_scores = (
        _scores([int(row["monetary_cents"]) for row in rated], lower_is_stronger=False)
        if rated
        else []
    )
    scored: dict[str, dict[str, Any]] = {}
    for row, days, r_score, f_score, m_score in zip(
        rated, recency_days, recency_scores, frequency_scores, monetary_scores, strict=True
    ):
        frequency = int(row["completed_rentals"])
        monetary = int(row["monetary_cents"])
        scored[str(row["customer_code"])] = {
            "recency_days": days,
            "recency_score": r_score,
            "frequency_score": f_score,
            "monetary_score": m_score,
            "rfm_cell": f"{r_score}{f_score}{m_score}",
            "rfm_total": r_score + f_score + m_score,
            "segment": _segment(r_score, f_score, m_score),
            "high_value": m_score >= 4,
            "average_rental_cents": _two_decimals(Fraction(monetary, frequency)),
        }
    rows: list[dict[str, Any]] = []
    for row in history:
        code = str(row["customer_code"])
        base: dict[str, Any] = {
            "customer_code": code,
            "name": str(row["name"]),
            "contact": str(row["contact"]),
            "blocked": bool(row["blocked"]),
            "completed_rentals": int(row["completed_rentals"]),
            "last_returned_at": row["last_returned_at"],
            "monetary_cents": int(row["monetary_cents"]),
        }
        if code in scored:
            base.update(scored[code])
        else:
            base.update(
                {
                    "recency_days": None,
                    "recency_score": None,
                    "frequency_score": None,
                    "monetary_score": None,
                    "rfm_cell": None,
                    "rfm_total": None,
                    "segment": "never_rented",
                    "high_value": False,
                    "average_rental_cents": None,
                }
            )
        rows.append(base)
    # Strongest first; unrated customers last, each group in a stable
    # order so ranks never depend on insertion order.
    rows.sort(
        key=lambda row: (
            row["rfm_total"] is None,
            -(row["rfm_total"] or 0),
            -int(row["monetary_cents"]),
            str(row["customer_code"]),
        )
    )
    for rank, row in enumerate(rows, start=1):
        row["rank"] = rank if row["rfm_total"] is not None else None
    return rows


def _segment_summary(rows: list[dict[str, Any]], rated_monetary: int) -> list[dict[str, Any]]:
    rated_count = sum(1 for row in rows if row["segment"] != "never_rented")
    summary: list[dict[str, Any]] = []
    for segment in _SEGMENTS:
        members = [row for row in rows if row["segment"] == segment]
        monetary = sum(int(row["monetary_cents"]) for row in members)
        summary.append(
            {
                "segment": segment,
                "customer_count": len(members),
                "customer_share_percent": (
                    _percent(len(members), rated_count) if segment != "never_rented" else None
                ),
                "monetary_cents": monetary,
                "monetary_share_percent": (
                    _percent(monetary, rated_monetary) if segment != "never_rented" else None
                ),
                "completed_rentals": sum(int(row["completed_rentals"]) for row in members),
                "average_recency_days": (
                    _two_decimals(
                        Fraction(sum(int(row["recency_days"]) for row in members), len(members))
                    )
                    if members and segment != "never_rented"
                    else None
                ),
                "average_frequency": (
                    _two_decimals(
                        Fraction(
                            sum(int(row["completed_rentals"]) for row in members), len(members)
                        )
                    )
                    if members and segment != "never_rented"
                    else None
                ),
                "customer_codes": [str(row["customer_code"]) for row in members],
            }
        )
    return summary


def segment_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only RFM segments for every customer at ``as_of``.

    Customers are ranked strongest first (RFM total, then monetary
    value, then code) with never-rented customers last and unranked;
    ``limit`` caps that list only, while segment summaries and totals
    always cover everyone. Segment customer and monetary shares
    divide by the rated population and its monetary value, and read
    ``None`` when there is nothing to divide by. ``as_of`` is an aware
    datetime or ISO-8601 text with an explicit offset; fractional
    seconds are refused (``bad_time``) rather than truncated.
    """
    checked_limit = _checked_limit(limit)
    moment = _evaluation_instant(as_of)
    rows = _rows(_history(store, format_instant(moment)), moment)
    rated = [row for row in rows if row["segment"] != "never_rented"]
    rated_monetary = sum(int(row["monetary_cents"]) for row in rated)
    counts = {segment: sum(1 for row in rows if row["segment"] == segment) for segment in _SEGMENTS}
    return {
        "as_of": format_instant(moment),
        "customers": rows[:checked_limit] if checked_limit is not None else rows,
        "segments": _segment_summary(rows, rated_monetary),
        "totals": {
            "customer_count": len(rows),
            "rated_customer_count": len(rated),
            "never_rented_count": counts["never_rented"],
            "completed_rentals": sum(int(row["completed_rentals"]) for row in rows),
            "monetary_cents": sum(int(row["monetary_cents"]) for row in rows),
            "rated_monetary_cents": rated_monetary,
            "champions_count": counts["champions"],
            "at_risk_count": counts["at_risk"],
            "cant_lose_count": counts["cant_lose"],
            "high_value_count": sum(1 for row in rated if row["high_value"]),
            "segment_counts": counts,
        },
    }


def customer_segment(
    store: Store,
    customer_code: str,
    *,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """One customer's RFM segment, keeping its fleet rank.

    An unknown code is ``customer_not_found`` rather than an unrated
    row: a mistyped code must not read as a never-rented customer.
    """
    code = require_code(customer_code, field="customer code")
    report = segment_report(store, as_of=as_of)
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {"as_of": report["as_of"], **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


segment_rows = _customer_rows_fn(
    "segment",
    "segment_report",
    "rank customer_code name blocked segment rfm_cell rfm_total recency_days "
    "recency_score completed_rentals frequency_score monetary_cents monetary_score "
    "high_value",
)
