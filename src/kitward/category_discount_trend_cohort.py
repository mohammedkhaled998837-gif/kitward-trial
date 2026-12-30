"""Cohort loading for the category discount trend report.

The even-split attribution rule lives in the trend engine, shared
with the depot scope; this module only binds it to categories.
"""

from __future__ import annotations

from typing import Any

from kitward.store import Store
from kitward.trend_engine import even_split_discount_cohort
from kitward.trend_support import CohortWindow as _CohortWindow


def aggregates(
    store: Store,
    cohort: _CohortWindow,
    depot: str | None,
) -> dict[str, Any]:
    """Per-category monthly discount sums in scope, plus reconciliation.

    Quoted cents split evenly across lines; list stays per line,
    so scope, out-of-scope and unattributed sum to the window
    exactly whatever the depot filter.
    """
    return even_split_discount_cohort(store, cohort, scope="category", cross_filter=depot)
