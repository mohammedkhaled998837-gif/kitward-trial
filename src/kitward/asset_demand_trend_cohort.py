"""Cohort loading for the asset demand trend report.

The register checks and set-based queries behind the report: depot and
category filter codes checked against the register, the assets in scope
with their current depot/category/status, and gross demand seconds with
distinct reservations per asset-month. Demand is gross clipped
asset-seconds of ``confirmed`` and ``fulfilled`` lines overlapping the
half-open window, each second attributed to the UTC month it falls in,
splitting lines at month boundaries, so asset months sum to the fleet
month and window total exactly. Overlapping lines on one asset both
count, and a hire spanning two assets counts once in each and once in
the fleet month.
"""

from __future__ import annotations

from datetime import datetime

from kitward.store import Store
from kitward.trend_support import demand_query


def demand(
    store: Store,
    starts: datetime,
    ends: datetime,
    month_index: dict[tuple[int, int], int],
    depot: str | None,
    category: str | None,
) -> tuple[dict[str, list[int]], dict[str, list[set[int]]], list[set[int]]]:
    """Gross demand seconds and distinct reservations per asset-month."""
    return demand_query(
        store,
        starts,
        ends,
        month_index,
        "assets.code",
        "asset_code",
        (("depots.code", depot), ("categories.code", category)),
    )
