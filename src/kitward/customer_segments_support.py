"""Support helpers for customer RFM segmentation."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.errors import ValidationError
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent

Instant = datetime | str

SEGMENTS = (
    "champions",
    "loyal",
    "potential_loyalists",
    "new_customers",
    "need_attention",
    "promising",
    "at_risk",
    "cant_lose",
    "about_to_sleep",
    "lost",
    "never_rented",
)
SECONDS_PER_DAY = 86_400


def evaluation_instant(as_of: Instant | None) -> datetime:
    # parse_instant truncates fractional seconds in text; refuse them
    # first so the truncation can never move a recency across a score.
    if isinstance(as_of, str) and "." in as_of:
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    return markers.stored_moment(as_of, field="as_of")


def aware_evaluation_instant(as_of: Instant | None) -> datetime:
    """Evaluation instant that also refuses a naive datetime outright."""
    if isinstance(as_of, str) and "." in as_of:
        raise ValidationError("as_of must not carry fractional seconds", code="bad_time")
    if isinstance(as_of, datetime) and (as_of.tzinfo is None or as_of.utcoffset() is None):
        raise ValidationError("as_of must carry a UTC offset", code="bad_time")
    return markers.stored_moment(as_of, field="as_of")


def scores(values: list[int], *, lower_is_stronger: bool) -> list[int]:
    """1-5 scores by exact midrank position; ties share a score."""
    count = len(values)
    if count == 1:
        return [3]
    result: list[int] = []
    for value in values:
        if lower_is_stronger:
            worse = sum(1 for other in values if other > value)
        else:
            worse = sum(1 for other in values if other < value)
        ties = sum(1 for other in values if other == value)
        position = Fraction(worse) + Fraction(ties - 1, 2)
        scaled = 4 * position / (count - 1)
        result.append(1 + min(4, scaled.numerator // scaled.denominator))
    return result


def segment(recency: int, frequency: int, monetary: int) -> str:
    if recency >= 4 and frequency >= 4:
        return "champions"
    if recency == 3 and frequency >= 4:
        return "loyal"
    if recency >= 4 and frequency >= 2:
        return "potential_loyalists"
    if recency >= 4:
        return "new_customers"
    if recency == 3 and frequency == 3:
        return "need_attention"
    if recency == 3:
        return "promising"
    if recency == 1 and frequency >= 4 and monetary >= 4:
        return "cant_lose"
    if frequency >= 3:
        return "at_risk"
    if recency == 2:
        return "about_to_sleep"
    return "lost"


def customer_report_rows(
    report: object,
    marker: str,
    source: str,
    keys: str | Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Customer rows from a named report, refusing foreign mappings.

    A report is recognised by its ``customers`` list whose rows carry
    ``customer_code`` and the report's ``marker`` key; anything else is
    refused ``bad_report`` naming the ``source`` function. Rows keep
    ``keys`` in order (space-separated names or a sequence), or the
    whole row when no keys are named.
    """
    customers = report.get("customers") if isinstance(report, Mapping) else None
    if not isinstance(customers, list) or not all(
        isinstance(row, Mapping) and "customer_code" in row and marker in row for row in customers
    ):
        raise ValidationError(f"report did not come from {source}", code="bad_report")
    if keys is None:
        return [dict(row) for row in customers]
    names = keys.split() if isinstance(keys, str) else keys
    return [{key: row[key] for key in names} for row in customers]


def customer_rows_fn(marker: str, source: str, keys: str | Sequence[str] | None = None):
    """Bind a customer report's rows reader once, refusal kept."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return customer_report_rows(report, marker, source, keys)

    return rows
