"""Post-rental satisfaction surveys.

A survey is the customer's verdict on one finished hire: a whole
score from 1 (poor) to 5 (excellent) plus an optional comment,
recorded once the rental has been returned. Surveys are audit
markers on the rental (action :data:`RECORDED_ACTION`, JSON detail),
so there is no surveys table and a survey's id is its marker's audit
id. One rental carries at most one survey -- a second verdict on the
same hire would double-count one experience in every average.

Summaries group surveys by the depots and categories of the assets
on the rental. A hire spanning two depots (or categories) counts
once in each group it touched, because both depots served that
customer; group counts can therefore sum above the survey total,
while the headline figures always count each survey once. Averages
are exact to two decimal places, half-up, and ``None`` -- never a
fabricated zero -- where a group has no surveys yet.

Limits: the marker convention is not proof -- the database file is
the security boundary, and a hand-written marker with unparseable
detail surfaces as an unreadable record that is counted but never
averaged. Attribution follows the assets' *current* depot and
category, so moving an asset restates which depot its past surveys
belong to. Scores are recorded, not solicited: sending the survey
and chasing low scores happen outside Kitward, with
:func:`low_score_followups` as the work list.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward import markers
from kitward.customer_surveys_records import (
    LOW_SCORE,
    MAX_SCORE,
    MIN_SCORE,
    RECORDED_ACTION,
)
from kitward.customer_surveys_records import (
    surveys as _surveys,
)
from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import optional_text, require_actor, require_code, require_int

__all__ = [
    "LOW_SCORE",
    "MAX_SCORE",
    "MIN_SCORE",
    "RECORDED_ACTION",
    "list_surveys",
    "low_score_followups",
    "record_survey",
    "survey_summary",
]


def _checked_rental_id(rental_id: int) -> int:
    return require_int(rental_id, field="rental_id", minimum=1, maximum=2**63 - 1)


def _checked_score(score: int, *, field: str = "score") -> int:
    return require_int(score, field=field, minimum=MIN_SCORE, maximum=MAX_SCORE)


def record_survey(
    store: Store,
    actor: str,
    rental_id: int,
    score: int,
    comment: str = "",
    at: datetime | str | None = None,
) -> dict[str, Any]:
    """Record the customer's verdict on a returned rental.

    Refused, writing nothing, while the rental is still out, when
    the survey instant predates the return, and when the rental
    already carries a survey: one hire, one verdict.
    """
    actor = require_actor(actor)
    rental_id = _checked_rental_id(rental_id)
    score = _checked_score(score)
    comment = optional_text(comment, field="comment", max_length=1000)
    moment = markers.stored_moment(at, field="at")
    with store.transaction():
        rental = store.fetch_one(
            "SELECT id, status, returned_at FROM rentals WHERE id = ?", (rental_id,)
        )
        if rental is None:
            raise NotFoundError(f"no rental with id {rental_id}", code="rental_not_found")
        if rental["status"] != "returned":
            raise StateError(
                f"rental {rental_id} is still out; surveys follow the return",
                code="rental_not_returned",
            )
        returned_at = parse_instant(str(rental["returned_at"]), field="returned_at")
        if moment < returned_at:
            raise ValidationError(
                "survey instant is before the rental was returned", code="bad_time"
            )
        existing, _ = _surveys(store)
        if any(survey["rental_id"] == rental_id for survey in existing):
            raise ConflictError(
                f"rental {rental_id} already has a satisfaction survey",
                code="duplicate_survey",
            )
        raw = store.fetch_one(
            "SELECT id FROM audit_log WHERE entity = 'rental' AND entity_id = ? AND action = ?",
            (rental_id, RECORDED_ACTION),
        )
        if raw is not None:
            raise StateError(
                f"rental {rental_id} has an unreadable survey record",
                code="survey_corrupt",
            )
        markers.write_marker(
            store,
            actor,
            RECORDED_ACTION,
            "rental",
            rental_id,
            {"score": score, "comment": comment, "recorded_at": format_instant(moment)},
        )
        surveys, _ = _surveys(store)
        return next(survey for survey in surveys if survey["rental_id"] == rental_id)


def list_surveys(
    store: Store,
    *,
    customer_code: str | None = None,
    max_score: int | None = None,
) -> dict[str, Any]:
    """Surveys oldest first, optionally for one customer or score cap.

    An unknown customer is an error, not an empty list. Unreadable
    markers are counted, never listed as surveys.
    """
    if customer_code is not None:
        customer_code = require_code(customer_code, field="customer_code")
        row = store.fetch_one("SELECT id FROM customers WHERE code = ?", (customer_code,))
        if row is None:
            raise NotFoundError(
                f"no customer with code {customer_code!r}", code="customer_not_found"
            )
    if max_score is not None:
        max_score = _checked_score(max_score, field="max_score")
    surveys, unreadable = _surveys(store)
    if customer_code is not None:
        surveys = [s for s in surveys if s["customer_code"] == customer_code]
    if max_score is not None:
        surveys = [s for s in surveys if s["score"] <= max_score]
    return {"surveys": surveys, "count": len(surveys), "unreadable_records": unreadable}


def _average(score_sum: int, count: int) -> float | None:
    if count == 0:
        return None
    return float(
        (Decimal(score_sum) / Decimal(count)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )


def _figures(surveys: list[dict[str, Any]]) -> dict[str, Any]:
    distribution = {
        str(score): sum(1 for s in surveys if s["score"] == score)
        for score in range(MIN_SCORE, MAX_SCORE + 1)
    }
    score_sum = sum(s["score"] for s in surveys)
    return {
        "count": len(surveys),
        "score_sum": score_sum,
        "average_score": _average(score_sum, len(surveys)),
        "low_score_count": sum(1 for s in surveys if s["score"] <= LOW_SCORE),
        "distribution": distribution,
    }


def _group_rows(
    store: Store, surveys: list[dict[str, Any]], *, table: str, key: str
) -> list[dict[str, Any]]:
    """One zero-filled row per registered depot/category, code order."""
    rows = store.fetch_all(f"SELECT code, name FROM {table} ORDER BY code")  # noqa: S608
    grouped: list[dict[str, Any]] = []
    for row in rows:
        subset = [s for s in surveys if row["code"] in s[key]]
        grouped.append({"code": row["code"], "name": row["name"], **_figures(subset)})
    return grouped


def survey_summary(
    store: Store,
    *,
    starts_at: datetime | str | None = None,
    ends_at: datetime | str | None = None,
) -> dict[str, Any]:
    """Exact survey figures overall, per depot and per category.

    The optional window is half-open over the survey instant:
    ``starts_at`` inclusive, ``ends_at`` exclusive. Every registered
    depot and category appears, zero-filled, so a silent depot reads
    as no data rather than vanishing from the report.
    """
    starts = markers.stored_moment(starts_at, field="starts_at") if starts_at else None
    ends = markers.stored_moment(ends_at, field="ends_at") if ends_at else None
    if starts is not None and ends is not None and ends <= starts:
        raise ValidationError("ends_at must be after starts_at", code="bad_window")
    surveys, unreadable = _surveys(store)
    if starts is not None:
        surveys = [
            s for s in surveys if parse_instant(s["recorded_at"], field="recorded_at") >= starts
        ]
    if ends is not None:
        surveys = [
            s for s in surveys if parse_instant(s["recorded_at"], field="recorded_at") < ends
        ]
    return {
        "starts_at": format_instant(starts) if starts else None,
        "ends_at": format_instant(ends) if ends else None,
        **_figures(surveys),
        "by_depot": _group_rows(store, surveys, table="depots", key="depot_codes"),
        "by_category": _group_rows(store, surveys, table="categories", key="category_codes"),
        "unreadable_records": unreadable,
    }


def low_score_followups(store: Store, *, threshold: int = LOW_SCORE) -> dict[str, Any]:
    """The follow-up work list: surveys at or below ``threshold``.

    Oldest first, so the customer who has waited longest for a call
    heads the list; contact details ride along from the register.
    """
    threshold = _checked_score(threshold, field="threshold")
    surveys, unreadable = _surveys(store)
    followups = [s for s in surveys if s["score"] <= threshold]
    return {
        "threshold": threshold,
        "followups": followups,
        "count": len(followups),
        "unreadable_records": unreadable,
    }
