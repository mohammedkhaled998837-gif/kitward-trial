"""Budget validation and pacing lines for maintenance budgets.

The caller-supplied budget mapping is checked and normalised here, and
each budget line (actual, committed, pacing, projection) is shaped here;
``maintenance_budget`` assembles the report from these pieces.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.trend_support import checked_limit as checked_limit
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded
from kitward.validation import require_code

Instant = datetime | str

# An exact fraction presented to two decimals, half away from zero.
two_places = rounded

BUDGET_FIELDS = ("preventive_cents", "corrective_cents", "total_cents")
COMPONENTS = ("preventive", "corrective", "total")
# At or above this share of budget a line is flagged at risk.
_AT_RISK_PERCENT = 90
_FRACTIONAL = re.compile(r"\.\d")


def _round_cents(value: Fraction) -> int:
    """A non-negative exact fraction of cents, half-up to whole cents."""
    return int(value + Fraction(1, 2))


def _checked_amount(value: Any, *, field: str) -> int:
    """Non-negative storable cents, refused without rendering the value."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be integer cents", code="bad_money")
    if value < 0 or value > MAX_AMOUNT_CENTS:
        raise ValidationError(f"{field} is outside the storable cent range", code="bad_money")
    return value


def instant(value: Instant, *, field: str) -> datetime:
    """An aware instant, fractions and offset-less tzinfo refused."""
    if isinstance(value, str):
        if _FRACTIONAL.search(value):
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        return parse_instant(value, field=field)
    if isinstance(value, datetime):
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time")
        if value.microsecond:
            raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
        return value
    raise ValidationError(f"{field} must be an ISO-8601 instant", code="bad_time")


def validate_budgets(store: Store, budgets: Mapping[str, Any]) -> dict[str, dict[str, int | None]]:
    """Check a budgets mapping and return it normalised, all three
    keys present, implied totals filled in. Stores nothing."""
    if not isinstance(budgets, Mapping):
        raise ValidationError("budgets must map category codes to budgets", code="bad_budgets")
    normalised: dict[str, dict[str, int | None]] = {}
    for category_code, raw in budgets.items():
        if not isinstance(category_code, str):
            raise ValidationError("budget keys must be category codes", code="bad_code")
        category = require_code(category_code, field="category code")
        if category in normalised:
            raise ValidationError(
                f"budgets list category {category!r} more than once", code="duplicate_category"
            )
        entry: dict[str, int | None] = {field: None for field in BUDGET_FIELDS}
        if isinstance(raw, Mapping):
            unknown = [f for f in raw if not isinstance(f, str) or f not in BUDGET_FIELDS]
            if unknown:
                raise ValidationError(
                    f"budget for category {category!r} has unknown fields", code="unknown_field"
                )
            if not raw:
                raise ValidationError(
                    f"budget for category {category!r} names no figure", code="bad_budgets"
                )
            for field in BUDGET_FIELDS:
                if field in raw:
                    entry[field] = _checked_amount(raw[field], field=f"{category} {field}")
        else:
            entry["total_cents"] = _checked_amount(raw, field=f"{category} budget")
        preventive, corrective = entry["preventive_cents"], entry["corrective_cents"]
        if entry["total_cents"] is None and preventive is not None and corrective is not None:
            entry["total_cents"] = preventive + corrective
        normalised[category] = entry

    known = {str(row["code"]) for row in store.fetch_all("SELECT code FROM categories")}
    unknown_categories = sorted(set(normalised) - known)
    if unknown_categories:
        raise NotFoundError(
            f"no category with code {', '.join(repr(code) for code in unknown_categories)}",
            code="category_not_found",
        )
    return normalised


def _status(budget: int | None, spend: int) -> str:
    if budget is None or spend > budget:
        return "no_budget" if budget is None else "over"
    return "at_risk" if budget > 0 and spend * 100 >= budget * _AT_RISK_PERCENT else "under"


def line(
    budget: int | None,
    actual: int,
    committed: int,
    *,
    elapsed: Fraction,
    remaining_days: Fraction,
) -> dict[str, Any]:
    """One budget line: actual, committed, pacing and projection."""
    expected = None if budget is None else _round_cents(budget * elapsed)
    projected = None if elapsed == 0 else _round_cents(Fraction(actual) / elapsed)
    remaining = None if budget is None else budget - actual - committed
    pace = (
        "no_budget"
        if expected is None
        else "over_pace"
        if actual > expected
        else "under_pace"
        if actual < expected
        else "on_pace"
    )
    allowable = (
        None
        if remaining is None or remaining_days == 0
        else two_places(Fraction(remaining) / remaining_days)
    )
    return {
        "budget_cents": budget,
        "actual_cents": actual,
        "committed_cents": committed,
        "variance_cents": None if budget is None else budget - actual,
        "remaining_after_committed_cents": remaining,
        "over_budget": budget is not None and actual > budget,
        "over_by_cents": 0 if budget is None else max(0, actual - budget),
        "utilisation_percent": None if budget is None else percent(actual, budget),
        "status": _status(budget, actual),
        "expected_cents": expected,
        "pace_variance_cents": None if expected is None else expected - actual,
        "pace_status": pace,
        "projected_cents": projected,
        "projected_variance_cents": (
            None if budget is None or projected is None else budget - projected
        ),
        "projected_status": "unknown" if projected is None else _status(budget, projected),
        "allowable_per_day_cents": allowable,
    }


def blank() -> dict[str, int]:
    fields = (
        "preventive_cents",
        "corrective_cents",
        "preventive_committed_cents",
        "corrective_committed_cents",
        "preventive_orders",
        "corrective_orders",
        "open_orders",
        "cancelled_orders",
    )
    return dict.fromkeys(fields, 0)
