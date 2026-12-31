"""Shared scaffolding for the per-category monthly trend reports."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.scoped_trend_support import scoped_report as _scoped_report

# One tally target: (month bucket, quoted share, line count, whether
# the bucket is a category bucket rather than fleet or unattributed).


def category_money_close(
    ranked: list[dict[str, Any]],
    wanted: str | None,
    checked_limit: int | None,
    start_text: str,
    end_text: str,
    segments: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    totals: dict[str, Any],
    depot: str | None,
    head: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The finished category money report envelope, keys in order."""
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=wanted, depot_code=depot) if head is None else head,
        entries_key="categories",
    )
