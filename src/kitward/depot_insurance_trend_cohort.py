"""Depot insurance trend cohort loading.

Per-depot monthly cover and premium in scope, plus the
out-of-scope and window reconciliation beside it. Policies come
from the insurance register itself, so readable and unreadable
markers are judged exactly as everywhere else; the asset's
current home decides the depot.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward import insurance
from kitward.asset_insurance_trend import _SUM_KEYS, _blank_month
from kitward.scoped_trend_support import (
    finish_seen_counts,
    insurance_contributions,
    segment_bounds,
)
from kitward.store import Store


def aggregates(
    store: Store,
    start: datetime,
    end: datetime,
    segments: list[dict[str, Any]],
    homes: dict[str, tuple[str, str]],
    category: str | None,
) -> dict[str, Any]:
    """Per-depot monthly cover/premium in scope, plus reconciliation.

    Policies come from the insurance register itself, so readable
    and unreadable markers are judged exactly as everywhere else;
    the asset's current home decides the depot.
    """
    bounds, by_month = segment_bounds(segments)
    monthly: dict[tuple[str, str], dict[str, Any]] = {}
    insurers_seen: dict[tuple[str, str], set[str]] = {}
    covered_seen: dict[tuple[str, str], set[str]] = {}
    active_seen: dict[tuple[str, str], set[str]] = {}
    outside, window = dict.fromkeys(_SUM_KEYS, 0), dict.fromkeys(_SUM_KEYS, 0)
    covered_at_end: dict[str, set[str]] = {}
    policies, unreadable = insurance._policies(store)
    for policy in policies:
        p_start: datetime = policy["_starts"]
        p_end: datetime = policy["_ends"]
        if p_end <= start or p_start >= end:
            continue
        asset_code = str(policy["asset_code"])
        depot_code, category_code = homes[asset_code]
        in_scope = category is None or category_code == category
        if in_scope and p_start < end <= p_end:
            covered_at_end.setdefault(depot_code, set()).add(asset_code)
        contributions, covered_months, start_month = insurance_contributions(
            policy, start, end, bounds, by_month
        )
        if in_scope and start_month is not None:
            key = (depot_code, start_month)
            insurers_seen.setdefault(key, set()).add(str(policy["insurer"]))
            active_seen.setdefault(key, set()).add(asset_code)
        if in_scope:
            for month in covered_months:
                covered_seen.setdefault((depot_code, month), set()).add(asset_code)
        for month, field, value in contributions:
            window[field] += value
            if not in_scope:
                outside[field] += value
                continue
            cell = monthly.setdefault((depot_code, month), _blank_month(by_month[month]))
            cell[field] += value
    finish_seen_counts(
        monthly,
        {
            "insurer_count": insurers_seen,
            "covered_asset_count": covered_seen,
            "active_asset_count": active_seen,
        },
    )
    covered_assets: dict[str, set[str]] = {}
    for (depot_code, _month), seen in covered_seen.items():
        covered_assets.setdefault(depot_code, set()).update(seen)
    return dict(
        monthly=monthly,
        covered_assets={code: len(seen) for code, seen in covered_assets.items()},
        covered_at_end={code: len(seen) for code, seen in covered_at_end.items()},
        outside=outside,
        window=window,
        unreadable_records=len(unreadable),
    )
