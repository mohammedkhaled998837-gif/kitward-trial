"""The one report calculation: months, trend, ranking, totals.

Entries finish one way -- decorate, trend, fields, reasons,
rank -- and a metric supplies only its value key, reading pair,
field rule and reasons. Shared boundary checks live here too.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kitward.scoped_trend_support import rank_entries
from kitward.trend_support import decorate_series_fn


def decorate_series(value_key: str, label: str, rates: Callable[..., Any]) -> Callable[..., Any]:
    """The shared month decoration for one value series."""
    return decorate_series_fn(value_key, label, rates)


def rank_by(
    entries: list[dict[str, Any]], value_keys: tuple[str, ...], code_key: str
) -> list[dict[str, Any]]:
    """Rank by the value keys descending, then code -- one rule."""
    return rank_entries(
        entries,
        key=lambda e: (*(-int(e[key]) for key in value_keys), e[code_key]),
    )
