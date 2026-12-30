"""Customer service quality: the service each customer received.

Read-only cohort over rentals returned in ``[starts_at, ends_at)``,
grouped by customer. The score is the quality of service delivered
to that customer, not the customer's own behaviour: satisfaction
(40, post-rental survey average rescaled from 1-5, only where
surveys exist), condition friction (20, damage plus cleaning net
charges against quoted value), billing fairness (15, net rental
charges above the quoted snapshot penalised, charging less never
is), delivery reliability (15, terminal deliveries/collections
completed within two hours of schedule, only where any ran) and
dispute-free (10, damage claims per completed rental). Components
that cannot be judged renormalise out, so a customer who never
answered a survey is scored on the service evidence that exists and
flagged ``no_surveys`` rather than punished for silence. Scores are
exact fractions, bands/ranking on the exact value, presentation
half-up 2dp. A customer with no rental returned in the window is
``unrated`` with a ``None`` score, never a fabricated zero.

Limits: surveys and claims are read as they stand today for cohort
rentals, so a late survey restates the window it belongs to;
friction charges may reflect the customer's own damage as much as
service, which is why satisfaction carries the largest weight.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.customer_service_quality_cohort import cohort as _cohort
from kitward.customer_service_quality_cohort import survey_scores as _survey_scores
from kitward.customer_service_quality_scoring import BANDS as _BANDS
from kitward.customer_service_quality_scoring import entry as _entry
from kitward.customer_service_quality_scoring import percent as _percent
from kitward.customer_service_quality_scoring import points as _points
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import MAX_WINDOW_DAYS
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import moment as _moment
from kitward.validation import require_code

Instant = datetime | str

__all__ = [
    "Instant",
    "customer_service_quality",
    "service_quality_report",
    "service_quality_rows",
]


def _window(starts_at: Instant, ends_at: Instant) -> tuple[datetime, datetime]:
    starts = _moment(starts_at, field="starts_at")
    ends = _moment(ends_at, field="ends_at")
    if ends <= starts or ends - starts > timedelta(days=MAX_WINDOW_DAYS):
        raise ValidationError("window must be positive and at most 3660 days", code="bad_window")
    return starts, ends


def _entries(
    store: Store, starts: datetime, ends: datetime
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Ranked customer entries (worst first) plus the raw cohort."""
    customers = store.fetch_all("SELECT code, name, contact, blocked FROM customers ORDER BY code")
    cohort = _cohort(store, starts, ends)
    scores = _survey_scores(store, {rental["rental_id"] for rental in cohort})
    by_customer: dict[str, list[dict[str, Any]]] = {}
    for rental in cohort:
        by_customer.setdefault(rental["customer_code"], []).append(rental)
    entries = [
        _entry(
            {
                "code": str(row["code"]),
                "name": str(row["name"]),
                "contact": str(row["contact"] or ""),
                "blocked": bool(row["blocked"]),
            },
            by_customer.get(str(row["code"]), []),
            scores,
        )
        for row in customers
    ]
    rated = sorted(
        (entry for entry in entries if entry["_exact_score"] is not None),
        key=lambda entry: (
            entry["_exact_score"],
            -entry["completed_rentals"],
            entry["customer_code"],
        ),
    )
    for position, entry in enumerate(rated, start=1):
        entry["rank"] = position
    unrated = sorted(
        (entry for entry in entries if entry["_exact_score"] is None),
        key=lambda entry: entry["customer_code"],
    )
    return rated + unrated, cohort


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if not key.startswith("_")}


def service_quality_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Service quality per customer for rentals returned in window.

    Read-only. Every registered customer appears, worst score first
    with unrated last; ``limit`` caps that list only, totals and the
    watchlist cover everyone.
    """
    starts, ends = _window(starts_at, ends_at)
    cap = _checked_limit(limit)
    entries, cohort = _entries(store, starts, ends)
    rated = [entry for entry in entries if entry["_exact_score"] is not None]
    exact_scores = [entry["_exact_score"] for entry in rated]
    band_counts = {band: 0 for band in (*_BANDS, "unrated")}
    for entry in entries:
        band_counts[entry["band"]] += 1
    watchlist = [
        {
            "customer_code": entry["customer_code"],
            "customer_contact": entry["customer_contact"],
            "score": entry["score"],
            "band": entry["band"],
            "reasons": entry["reasons"],
        }
        for entry in rated
        if entry["band"] in ("poor", "critical")
    ]
    totals = {
        "customers": len(entries),
        "rated_customers": len(rated),
        "unrated_customers": len(entries) - len(rated),
        "completed_rentals": len(cohort),
        "surveys": sum(entry["surveys"] for entry in entries),
        "survey_coverage_percent": _percent(
            sum(entry["surveys"] for entry in entries), len(cohort)
        ),
        "low_satisfaction_surveys": sum(entry["low_satisfaction_surveys"] for entry in entries),
        "average_score": (
            _points(sum(exact_scores, Fraction(0)) / len(exact_scores)) if exact_scores else None
        ),
        "worst_customer": rated[0]["customer_code"] if rated else None,
        "quoted_cents": sum(entry["quoted_cents"] for entry in entries),
        "friction_cents": sum(entry["friction_cents"] for entry in entries),
        "deliveries_terminal": sum(entry["deliveries_terminal"] for entry in entries),
        "deliveries_failed": sum(entry["deliveries_failed"] for entry in entries),
        "claims": sum(entry["claims"] for entry in entries),
        "open_claims": sum(entry["open_claims"] for entry in entries),
        "watchlist_count": len(watchlist),
    }
    listed = entries[:cap] if cap is not None else entries
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        "customers": [_public(entry) for entry in listed],
        "listed_customers": len(listed),
        "band_counts": band_counts,
        "watchlist": watchlist,
        "totals": totals,
    }


def customer_service_quality(
    store: Store, customer_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One customer's service quality, keeping its fleet rank.

    Unknown customers are ``customer_not_found``; a customer with no
    rental returned in the window answers unrated, rank ``None``.
    """
    starts, ends = _window(starts_at, ends_at)
    code = require_code(customer_code, field="customer_code")
    row = store.fetch_one("SELECT code FROM customers WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no customer with code {code!r}", code="customer_not_found")
    entries, _ = _entries(store, starts, ends)
    entry = next(item for item in entries if item["customer_code"] == code)
    return {
        "starts_at": format_instant(starts),
        "ends_at": format_instant(ends),
        **_public(entry),
    }


def service_quality_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report's customer list for CSV/table rendering."""
    customers = report.get("customers") if isinstance(report, Mapping) else None
    if not isinstance(customers, list) or any(
        not isinstance(entry, Mapping) or "customer_code" not in entry for entry in customers
    ):
        raise ValidationError("not a service quality report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for entry in customers:
        components = entry.get("components") or {}
        rows.append(
            {
                "rank": entry.get("rank"),
                "customer_code": entry["customer_code"],
                "score": entry.get("score"),
                "band": entry.get("band"),
                "satisfaction": components.get("satisfaction"),
                "condition_friction": components.get("condition_friction"),
                "billing_fairness": components.get("billing_fairness"),
                "delivery_reliability": components.get("delivery_reliability"),
                "dispute_free": components.get("dispute_free"),
                "completed_rentals": entry.get("completed_rentals"),
                "surveys": entry.get("surveys"),
                "average_survey_score": entry.get("average_survey_score"),
                "quoted_cents": entry.get("quoted_cents"),
                "friction_cents": entry.get("friction_cents"),
                "deliveries_failed": entry.get("deliveries_failed"),
                "open_claims": entry.get("open_claims"),
                "reasons": ",".join(entry.get("reasons") or []),
            }
        )
    return rows
