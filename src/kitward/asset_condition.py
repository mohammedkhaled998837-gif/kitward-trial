"""Asset condition scoring from inspections, damage and photo evidence.

One read-only report answering how each asset is holding up, scored
0 to 100 with 100 pristine. The score is 100 minus three exact
deductions, floored at zero, so every point lost names its cause:

- **Inspections (up to 45).** No inspection inside the window costs
  15: unknown condition is not good condition. A latest inspection
  that failed costs 30, and the failure share of the window's
  inspections costs up to 15 more, so an asset that fails every time
  and failed last loses the full 45 while one that recovered to a
  pass keeps only its history share.
- **Damage (up to 35).** Damage money in the window is the larger of
  inspection-recorded damage and claim damage (assessed where known,
  claimed otherwise, rejected claims excluded): the same incident
  usually appears in both places, and counting it twice would punish
  paperwork, not condition. The deduction is twice the damage share
  of replacement cost, capped at 35, so damage worth half the asset
  maxes the component. A zero replacement cost with any damage also
  maxes it; the ratio itself is then ``None``, never invented.
- **Photo evidence (up to 20).** Returned rental lines in the window
  should carry a checkout and a return photo; the missing share of
  those sides costs up to 15. No inspection photo in the window
  costs 5 more. Photos count only when taken and registered at or
  before the evaluation instant, so a late filing cannot rewrite an
  earlier score. Unreadable photo markers satisfy nothing and are
  counted, never guessed at.

Evidence is judged in the trailing ``window_days`` ending at
``as_of`` (start exclusive, ``as_of`` inclusive). Deterioration
recomputes the same score at ``as_of - compare_days`` over its own
trailing window; an asset is deteriorating when the exact score fell
by at least ``deterioration_threshold`` points. Assets not yet in
service at ``as_of`` are excluded and counted; an asset born after
the comparison instant has no previous score and cannot deteriorate.

Bands are fixed: ``good`` from 85, ``fair`` from 70, ``poor`` from
50, ``critical`` below. Scores are exact rationals rounded half-up
to two decimals only for presentation; band and deterioration
decisions use the exact score.

Limits: claim status and assessed amounts are current register
state, so a claim rejected after ``as_of`` is excluded even from an
earlier score; inspection and photo timing, by contrast, is judged
as recorded. Damage charges on rentals are not used because they
name a rental, not an asset, and splitting them across a multi-asset
hire would invent attribution the ledger does not carry.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_condition_cohort import load as _load
from kitward.asset_condition_scoring import present as _present
from kitward.asset_condition_scoring import score_at as _score_at
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import report_asset_entry_fn as _report_asset_entry_fn
from kitward.markers import stored_moment as _checked_instant
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

Instant = datetime | str

DEFAULT_WINDOW_DAYS = 365
DEFAULT_COMPARE_DAYS = 90
DEFAULT_DETERIORATION_THRESHOLD = 10
MAX_DAYS = 3650

__all__ = [
    "DEFAULT_COMPARE_DAYS",
    "DEFAULT_DETERIORATION_THRESHOLD",
    "DEFAULT_WINDOW_DAYS",
    "MAX_DAYS",
    "Instant",
    "asset_condition",
    "condition_report",
    "condition_rows",
    "deterioration_list",
]


def condition_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    compare_days: int = DEFAULT_COMPARE_DAYS,
    deterioration_threshold: int = DEFAULT_DETERIORATION_THRESHOLD,
) -> dict[str, Any]:
    """Score every asset's condition, worst first, with deterioration.

    Rows sort by exact score ascending, then exact change ascending
    (assets with no previous score last among equals), then code.
    ``deteriorating`` repeats the deteriorating codes in row order.
    Read-only.
    """
    moment = _checked_instant(as_of, field="as_of")
    window_days = require_int(window_days, field="window_days", minimum=1, maximum=MAX_DAYS)
    compare_days = require_int(compare_days, field="compare_days", minimum=1, maximum=MAX_DAYS)
    deterioration_threshold = require_int(
        deterioration_threshold,
        field="deterioration_threshold",
        minimum=1,
        maximum=100,
    )
    cohort = _load(store, moment)
    assets = cohort.assets
    inspections = cohort.inspections
    claims = cohort.claims
    returned = cohort.returned
    photos_by_code = cohort.photos_by_code
    unreadable = cohort.unreadable

    previous_moment = moment - timedelta(days=compare_days)
    scored: list[tuple[dict[str, Any], Fraction, Fraction | None]] = []
    excluded = 0
    for asset in assets:
        in_service = parse_instant(str(asset["created_at"]), field="created_at")
        if in_service > moment:
            excluded += 1
            continue
        asset_id = int(asset["id"])
        evidence = (
            inspections.get(asset_id, []),
            claims.get(asset_id, []),
            returned.get(asset_id, []),
            photos_by_code.get(str(asset["code"]), []),
        )
        entry, score = _score_at(asset, *evidence, moment, window_days)
        change: Fraction | None = None
        if in_service <= previous_moment:
            _previous, previous_score = _score_at(asset, *evidence, previous_moment, window_days)
            change = score - previous_score
            entry["previous_score"] = _present(previous_score)
            entry["score_change"] = _present(change)
        else:
            entry["previous_score"] = None
            entry["score_change"] = None
        entry["deteriorating"] = change is not None and change <= -deterioration_threshold
        if entry["deteriorating"]:
            entry["reasons"] = [*entry["reasons"], "deteriorating"]
        scored.append((entry, score, change))
    scored.sort(
        key=lambda item: (
            item[1],
            item[2] is None,
            item[2] if item[2] is not None else Fraction(0),
            item[0]["asset_code"],
        )
    )
    entries = [entry for entry, _score, _change in scored]
    deteriorating = [entry for entry in entries if entry["deteriorating"]]
    average = (
        _present(sum((score for _e, score, _c in scored), Fraction(0)) / len(scored))
        if scored
        else None
    )

    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            groups.setdefault(str(entry[key]), []).append(entry)
        return [
            {
                key: name,
                "asset_count": len(group),
                "deteriorating_count": sum(1 for entry in group if entry["deteriorating"]),
                "critical_count": sum(1 for entry in group if entry["band"] == "critical"),
            }
            for name, group in sorted(groups.items())
        ]

    return {
        "as_of": format_instant(moment),
        "window_days": window_days,
        "compare_days": compare_days,
        "deterioration_threshold": deterioration_threshold,
        "assets": entries,
        "asset_count": len(entries),
        "average_score": average,
        "by_band": {
            band: sum(1 for entry in entries if entry["band"] == band)
            for band in ("good", "fair", "poor", "critical")
        },
        "deteriorating": [entry["asset_code"] for entry in deteriorating],
        "deteriorating_count": len(deteriorating),
        "by_depot": rollup("depot_code"),
        "by_category": rollup("category_code"),
        "unreadable_photo_records": unreadable,
        "excluded_not_in_service": excluded,
    }


asset_condition = _report_asset_entry_fn(
    "asset_condition",
    condition_report,
    ("as_of", "window_days", "compare_days", "deterioration_threshold"),
    "One asset's condition entry; unknown or unborn assets refuse.",
)


def deterioration_list(
    store: Store,
    *,
    as_of: Instant | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    compare_days: int = DEFAULT_COMPARE_DAYS,
    deterioration_threshold: int = DEFAULT_DETERIORATION_THRESHOLD,
) -> dict[str, Any]:
    """Only the deteriorating assets, steepest exact fall first."""
    report = condition_report(
        store,
        as_of=as_of,
        window_days=window_days,
        compare_days=compare_days,
        deterioration_threshold=deterioration_threshold,
    )
    entries = [entry for entry in report["assets"] if entry["deteriorating"]]
    entries.sort(key=lambda entry: (entry["score_change"], entry["asset_code"]))
    return {
        "as_of": report["as_of"],
        "window_days": report["window_days"],
        "compare_days": report["compare_days"],
        "deterioration_threshold": report["deterioration_threshold"],
        "assets": entries,
        "deteriorating": [entry["asset_code"] for entry in entries],
        "deteriorating_count": len(entries),
        "unreadable_photo_records": report["unreadable_photo_records"],
    }


condition_rows = _projected_rows_fn(
    "a condition report",
    "asset_code depot_code category_code status condition_score band "
    "previous_score score_change deteriorating inspection_count "
    "inspection_failures damage_cents missing_photo_sides",
)
