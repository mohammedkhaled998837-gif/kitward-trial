"""Booking quality: how cleanly each booking ran, scored exactly.

Read-only cohort over reservations created in ``[starts_at, ends_at)``.
Each booking earns points only on components already judgeable and
the score renormalises over those, so a booking still out is
provisional, not punished for a return that has not happened:
completion (30: returned 30, out 18, confirmed pending 12, draft
pending 6, cancelled/expired 0); checkout and return punctuality
(10 each: full within two hours' grace, nothing at forty-eight
hours late, linear between, early never penalised); condition (20,
returned only: damage plus cleaning against quoted); settlement
(20, returned with a bill: cash over billed scaled down by any
write-off share, deposit custody never settlement); quote accuracy
(10: net rental charges against the quoted snapshot). Scores are
exact fractions, bands/ranking on the exact value, presentation
half-up 2dp. Depot/category use the first line by depot then asset
code; no lines is ``unattributed``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.booking_quality_cohort import BANDS as _BANDS
from kitward.booking_quality_cohort import COMPONENTS as _COMPONENTS
from kitward.booking_quality_cohort import cohort as _cohort
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import checked_limit as _checked_limit
from kitward.trend_support import checked_window
from kitward.trend_support import grouped_entries as _grouped_entries
from kitward.trend_support import known_code as _known_code
from kitward.trend_support import moment as _moment
from kitward.trend_support import rounded as _points

Instant = datetime | str


_PUBLIC_KEYS = (
    *("reservation_id", "customer_code", "status", "outcome", "band", "provisional"),
    *("asset_codes", "depot_code", "category_code", "lead_seconds"),
    *("checkout_delay_seconds", "return_late_seconds", "quoted_cents"),
    *("deposit_cents", "billed_cents", "rental_cents", "damage_cents"),
    *("cleaning_cents", "late_cents", "cash_cents", "writeoff_cents"),
    *("outstanding_cents", "deposit_held_cents", "deposit_refunded_cents", "reasons"),
)


def _public(entry: dict[str, Any]) -> dict[str, Any]:
    result = {key: entry[key] for key in _PUBLIC_KEYS}
    result["score"] = _points(entry["score"])
    result["components"] = {
        name: (
            None
            if entry["earned"][name] is None
            else {"earned": _points(entry["earned"][name]), "max": entry["maxima"][name]}
        )
        for name in _COMPONENTS
    }
    for key in ("created_at", "starts_at", "checked_out_at", "due_at", "returned_at"):
        result[key] = format_instant(entry[key]) if entry[key] else None
    return result


def _summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    scores = sorted(entry["score"] for entry in entries)
    count = len(entries)
    if count:
        middle = count // 2
        median = scores[middle] if count % 2 else (scores[middle - 1] + scores[middle]) / 2
        mean: Fraction | None = sum(scores, Fraction(0)) / count
    else:
        median, mean = None, None
    quoted = sum(entry["quoted_cents"] for entry in entries)
    weighted = (
        sum((entry["score"] * entry["quoted_cents"] for entry in entries), Fraction(0)) / quoted
        if quoted > 0
        else None
    )
    return dict(
        booking_count=count,
        mean_score=_points(mean) if mean is not None else None,
        median_score=_points(median) if median is not None else None,
        quoted_weighted_mean_score=_points(weighted) if weighted is not None else None,
        band_counts={band: sum(1 for e in entries if e["band"] == band) for band in _BANDS},
        perfect_count=sum(1 for e in entries if e["score"] == 100),
        provisional_count=sum(1 for e in entries if e["provisional"]),
        quoted_cents=quoted,
        billed_cents=sum(e["billed_cents"] for e in entries),
    )


def booking_quality_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    customer_code: str | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read-only booking quality for reservations created in window.

    Depot/category filters use the first line; ``limit`` caps the
    worst-first ``bookings`` list only, never totals or groupings.
    Unknown filter codes are typed not-found, never an empty report.
    """
    start, end, _ = checked_window(starts_at, ends_at, moment_fn=_moment)
    checked_limit = _checked_limit(limit)
    customer = _known_code(store, "customers", customer_code, field="customer")
    depot = _known_code(store, "depots", depot_code, field="depot")
    category = _known_code(store, "categories", category_code, field="category")

    entries = _cohort(
        store,
        "r.created_at >= ? AND r.created_at < ?",
        (format_instant(start), format_instant(end)),
    )
    for key, wanted in (
        ("customer_code", customer),
        ("depot_code", depot),
        ("category_code", category),
    ):
        if wanted is not None:
            entries = [entry for entry in entries if entry[key] == wanted]

    totals = _summary(entries)
    worst = (
        min(entries, key=lambda e: (e["score"], -e["quoted_cents"], e["reservation_id"]))
        if entries
        else None
    )
    for key in (
        "cash_cents",
        "writeoff_cents",
        "outstanding_cents",
        "damage_cents",
        "cleaning_cents",
        "late_cents",
    ):
        totals[key] = sum(entry[key] for entry in entries)
    at_risk = [e for e in entries if e["band"] in ("poor", "critical")]
    totals.update(
        returned_deposit_outstanding_cents=sum(
            e["deposit_held_cents"] - e["deposit_refunded_cents"]
            for e in entries
            if e["outcome"] == "returned"
        ),
        at_risk_count=len(at_risk),
        at_risk_quoted_cents=sum(e["quoted_cents"] for e in at_risk),
        missing_confirmation_audit_count=sum(1 for e in entries if e["missing_confirmation_audit"]),
        worst_reservation_id=worst["reservation_id"] if worst else None,
        worst_score=_points(worst["score"]) if worst else None,
    )
    components = {}
    for name in _COMPONENTS:
        applicable = [e for e in entries if e["earned"][name] is not None]
        earned: Fraction = sum((e["earned"][name] or Fraction(0) for e in applicable), Fraction(0))
        maximum = sum(e["maxima"][name] for e in applicable)
        components[name] = dict(
            applicable_count=len(applicable),
            earned_points=_points(earned),
            max_points=maximum,
            percent=_points(100 * earned / maximum) if maximum else None,
        )

    by_customer = []
    customers: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        customers.setdefault(entry["customer_code"], []).append(entry)
    for code, members in customers.items():
        row = dict(
            customer_code=code,
            customer_name=members[0]["customer_name"],
            blocked=members[0]["blocked"],
        )
        by_customer.append({**row, **_summary(members)})
    by_customer.sort(
        key=lambda r: (r["mean_score"] is None, r["mean_score"] or 0, r["customer_code"])
    )
    month_groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        month_groups.setdefault(entry["created_at"].strftime("%Y-%m"), []).append(entry)
    by_month = [{"month": label, **_summary(month_groups[label])} for label in sorted(month_groups)]

    ranked = sorted(entries, key=lambda e: (e["score"], -e["quoted_cents"], e["reservation_id"]))
    selected = ranked[:checked_limit] if checked_limit else ranked
    return dict(
        starts_at=format_instant(start),
        ends_at=format_instant(end),
        filters=dict(customer_code=customer, depot_code=depot, category_code=category),
        totals=totals,
        components=components,
        by_customer=by_customer,
        customer_count=len(by_customer),
        by_depot=_grouped_entries(entries, "depot_code", _summary),
        by_category=_grouped_entries(entries, "category_code", _summary),
        by_created_month=by_month,
        bookings=[_public(entry) for entry in selected],
        booking_count=len(selected),
        truncated=len(selected) < len(entries),
    )


def booking_quality(store: Store, reservation_id: int) -> dict[str, Any]:
    """One booking's quality; absurd ids and unknown are refused."""
    if (
        isinstance(reservation_id, bool)
        or not isinstance(reservation_id, int)
        or not 1 <= reservation_id <= 2**63 - 1
    ):
        raise ValidationError("reservation_id must be a positive integer", code="bad_int")
    entries = _cohort(store, "r.id = ?", (reservation_id,))
    if not entries:
        raise NotFoundError(
            f"reservation {reservation_id} does not exist", code="reservation_not_found"
        )
    return _public(entries[0])


def booking_quality_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten the worst-first bookings for CSV/table rendering.

    Rows follow the report's ``bookings`` list, so a ``limit`` on
    the report limits the rows too; totals stay on the report.
    """
    bookings = report.get("bookings") if isinstance(report, Mapping) else None
    if not isinstance(bookings, list) or not all(
        isinstance(row, Mapping) and "reservation_id" in row and "score" in row for row in bookings
    ):
        raise ValidationError("not a booking quality report", code="bad_report")
    keys = (
        *("reservation_id", "customer_code", "status", "outcome", "band", "score"),
        *("provisional", "depot_code", "category_code", "quoted_cents"),
        *("billed_cents", "cash_cents", "writeoff_cents", "outstanding_cents"),
    )
    return [
        {**{key: row[key] for key in keys}, "reasons": ",".join(row["reasons"])} for row in bookings
    ]


__all__ = ["booking_quality", "booking_quality_report", "booking_quality_rows"]
