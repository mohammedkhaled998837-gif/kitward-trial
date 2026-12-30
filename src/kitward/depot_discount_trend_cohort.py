"""Depot discount trend cohort: monthly loading and reconciliation.

The even-split attribution rule lives in the trend engine, shared
with the category scope; this module only binds it to depots and
re-exports the shared month shape under its historical names.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend_engine import DISCOUNT_BANDS as BANDS
from kitward.trend_engine import DISCOUNT_SUM_KEYS as SUM_KEYS
from kitward.trend_engine import discount_add_share as add_share
from kitward.trend_engine import discount_blank_month as blank_month
from kitward.trend_engine import even_split_discount_cohort
from kitward.trend_support import CohortWindow as _CohortWindow

__all__ = ["BANDS", "SUM_KEYS", "add_share", "aggregates", "blank_month"]


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly discount sums in scope, plus reconciliation.

    Quoted cents split evenly across lines; list stays per line,
    so scope, out-of-scope and unattributed sum to the window
    exactly whatever the category filter.
    """
    return even_split_discount_cohort(store, cohort, scope="depot", cross_filter=category)
