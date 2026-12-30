"""Kit insurance trend cohort: per-kit monthly cover and premium.

Policies come from the insurance register itself, so readable and
unreadable markers are judged exactly as everywhere else; current
kit membership decides attribution. Beside the kit-attributed
figures, ``distinct`` counts each policy on a kitted asset once
and ``unkitted`` the policies on assets in no kit.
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

PREFIXES = ("distinct", "unkitted")


def aggregates(
    store: Store,
    start: datetime,
    end: datetime,
    segments: list[dict[str, Any]],
    kits_of_code: dict[str, list[int]],
) -> dict[str, Any]:
    """Per-kit monthly cover/premium, plus distinct/unkitted totals."""
    bounds, by_month = segment_bounds(segments)
    monthly: dict[tuple[int, str], dict[str, Any]] = {}
    beside = {
        prefix: {month: _blank_month(segment) for month, segment in by_month.items()}
        for prefix in PREFIXES
    }
    insurers_seen: dict[tuple[Any, str], set[str]] = {}
    covered_seen: dict[tuple[Any, str], set[str]] = {}
    active_seen: dict[tuple[Any, str], set[str]] = {}
    covered_at_end: dict[Any, set[str]] = {}
    window = dict.fromkeys(_SUM_KEYS, 0)
    policies, unreadable = insurance._policies(store)
    for policy in policies:
        p_start: datetime = policy["_starts"]
        p_end: datetime = policy["_ends"]
        if p_end <= start or p_start >= end:
            continue
        asset_code = str(policy["asset_code"])
        kit_ids = kits_of_code.get(asset_code, [])
        prefix = "distinct" if kit_ids else "unkitted"
        owners: list[Any] = [prefix, *kit_ids]
        if p_start < end <= p_end:
            for owner in owners:
                covered_at_end.setdefault(owner, set()).add(asset_code)
        contributions, covered_months, start_month = insurance_contributions(
            policy, start, end, bounds, by_month
        )
        if start_month is not None:
            for owner in owners:
                insurers_seen.setdefault((owner, start_month), set()).add(str(policy["insurer"]))
                active_seen.setdefault((owner, start_month), set()).add(asset_code)
        for month in covered_months:
            for owner in owners:
                covered_seen.setdefault((owner, month), set()).add(asset_code)
        for month, field, value in contributions:
            window[field] += value
            beside[prefix][month][field] += value
            for kit_id in kit_ids:
                cell = monthly.setdefault((kit_id, month), _blank_month(by_month[month]))
                cell[field] += value
    seen = {
        "insurer_count": insurers_seen,
        "covered_asset_count": covered_seen,
        "active_asset_count": active_seen,
    }
    finish_seen_counts(monthly, seen)
    for prefix in PREFIXES:
        finish_seen_counts({(prefix, month): cell for month, cell in beside[prefix].items()}, seen)
    covered_assets: dict[int, set[str]] = {}
    for (owner, _month), seen_assets in covered_seen.items():
        if isinstance(owner, int):
            covered_assets.setdefault(owner, set()).update(seen_assets)
    return dict(
        monthly=monthly,
        beside=beside,
        covered_assets={kit_id: len(seen_assets) for kit_id, seen_assets in covered_assets.items()},
        covered_at_end={owner: len(seen_assets) for owner, seen_assets in covered_at_end.items()},
        window=window,
        unreadable_records=len(unreadable),
    )
