"""Support helpers for customer RFM segmentation."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import DAY_SECONDS as SECONDS_PER_DAY
from kitward.errors import NotFoundError, ValidationError
from kitward.markers import evaluation_instant as evaluation_instant
from kitward.markers import evaluation_instant_fn
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import median_fraction as _median_fraction
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as _rounded
from kitward.validation import require_code

__all__ = [
    "SECONDS_PER_DAY",
    "SEGMENTS",
    "aware_evaluation_instant",
    "customer_entry",
    "customer_report_rows",
    "customer_rows_fn",
    "evaluation_instant",
    "registered_customer_code",
    "risk_ranking",
    "risk_totals",
    "risk_watchlist",
    "scores",
    "segment",
    "single_customer_risk",
]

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


aware_evaluation_instant = evaluation_instant_fn("as_of must carry a UTC offset")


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


def customer_rows_fn(
    marker: str, source: str, keys: str | Sequence[str] | None = None
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """Bind a customer report's rows reader once, refusal kept."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return customer_report_rows(report, marker, source, keys)

    return rows


def customer_entry(report: Mapping[str, Any], code: str, *header_keys: str) -> dict[str, Any]:
    """One customer's row from a fleet report, header keys first.

    An unknown code is ``customer_not_found``, never an unrated row:
    a mistyped code must not read as a customer with no history.
    """
    for row in report["customers"]:
        if row["customer_code"] == code:
            return {**{key: report[key] for key in header_keys}, **row}
    raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")


def registered_customer_code(
    store: Store, customer_code: str, moment: datetime, *, after_message: str
) -> str:
    """A customer code registered by ``moment``, refused by name otherwise."""
    code = require_code(customer_code, field="customer code")
    found = store.fetch_one("SELECT created_at FROM customers WHERE code = ?", (code,))
    if found is None:
        raise NotFoundError(f"customer {code!r} does not exist", code="customer_not_found")
    if str(found["created_at"]) > format_instant(moment):
        raise ValidationError(after_message.format(code=code), code="bad_time")
    return code


RISK_BANDS = ("critical", "high", "elevated", "watch", "low", "unrated")


def risk_ranking(
    rows: list[dict[str, Any]], tiebreak: Callable[[dict[str, Any]], int]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Rated worst first, unrated last, ranks written onto the rows.

    Exact score decides, then the report's money tiebreak, then
    code; unrated rows rank ``None`` in code order.
    """
    rated = [row for row in rows if row["_score_exact"] is not None]
    rated.sort(key=lambda r: (-r["_score_exact"], -tiebreak(r), str(r["customer_code"])))
    unrated = sorted(
        (row for row in rows if row["_score_exact"] is None),
        key=lambda r: str(r["customer_code"]),
    )
    for position, row in enumerate(rated, start=1):
        row["rank"] = position
    for row in unrated:
        row["rank"] = None
    return rated, unrated, rated + unrated


def risk_watchlist(rated: list[dict[str, Any]], keys: str) -> list[dict[str, Any]]:
    """Critical/high rows in rank order, projected to ``keys``."""
    names = keys.split()
    return [
        {key: row[key] for key in names} for row in rated if row["band"] in ("critical", "high")
    ]


def risk_totals(
    rows: list[dict[str, Any]],
    rated: list[dict[str, Any]],
    unrated: list[dict[str, Any]],
    excluded: int,
    extras: dict[str, Any],
    watchlist: list[dict[str, Any]],
    watchlist_value_key: str,
) -> dict[str, Any]:
    """The shared risk-report totals, report extras in the middle."""
    counts = {band: sum(1 for row in rows if row["band"] == band) for band in RISK_BANDS}
    scores = sorted(row["_score_exact"] for row in rated)
    average = sum(scores, Fraction(0)) / len(scores) if scores else None
    median = _median_fraction(scores)
    return {
        "customer_count": len(rows),
        "rated_count": len(rated),
        "unrated_count": len(unrated),
        "excluded_not_registered_count": excluded,
        "band_counts": counts,
        "average_score": _rounded(average) if average is not None else None,
        "median_score": _rounded(median) if median is not None else None,
        **extras,
        "watchlist_count": len(watchlist),
        watchlist_value_key: sum(
            int(entry[watchlist_value_key.removeprefix("watchlist_")]) for entry in watchlist
        ),
    }


def single_customer_risk(
    store: Store,
    customer_code: str,
    moment: Any,
    report_fn: Callable[[], dict[str, Any]],
    prefix_keys: tuple[str, ...] = ("as_of",),
) -> dict[str, Any]:
    """One customer's risk row, keeping its fleet rank.

    Unknown codes are ``customer_not_found`` and a customer
    registered after ``as_of`` is ``bad_time``; neither reads as an
    unrated customer. The report is built only after both checks.
    """
    code = registered_customer_code(
        store,
        customer_code,
        moment,
        after_message="customer {code!r} was not registered at as_of",
    )
    return customer_entry(report_fn(), code, *prefix_keys)
