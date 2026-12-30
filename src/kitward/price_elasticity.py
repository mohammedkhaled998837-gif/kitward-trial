"""Rate-change impact: utilisation and revenue before versus after.

Every recorded daily-rate change (see :mod:`kitward.price_history`)
splits an asset's life at the instant the new rate takes effect;
this report measures the ``window_days`` before it against the
``window_days`` after it. Utilisation is merged booked seconds
from confirmed/fulfilled lines clipped to each window (overlaps
merge, drafts and cancellations never count). Revenue is charges
created in each window, attributed exactly as
:func:`kitward.reports.revenue` attributes them to depots: even
shares across the rental's lines, remainder cents to the first
line by depot then asset code. Elasticity is the relative
utilisation change over the relative price change, from exact
fractions: below -1 ``elastic``, -1 ``unit_elastic``, between -1
and 0 ``inelastic``, positive ``perverse``.

Windows are half-open: the before side never starts before
registration or the previous change, the after side never runs
past the next change or the evaluation instant, and each side
reports its actual length and completeness. An empty side, a
zero old rate, or nothing booked before means
``insufficient_data`` with reasons named, never an invented
zero. Percentages are two decimals, half-up, ``None`` over a
zero denominator (or non-positive revenue).

Observation, not causation: seasonality can move both windows,
charges post at creation, and hires booked at the old snapshot
rate still count after a change. Drifted histories are excluded
from the fleet report and refused for a single asset.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import timedelta
from fractions import Fraction
from typing import Any

from kitward.elasticity_data import _assets, _changes_by_asset, _history_sound
from kitward.errors import NotFoundError, StateError, ValidationError
from kitward.price_elasticity_measure import MAX_LIMIT as _MAX_LIMIT
from kitward.price_elasticity_measure import MAX_WINDOW_DAYS as _MAX_WINDOW_DAYS
from kitward.price_elasticity_measure import Instant
from kitward.price_elasticity_measure import booked as _booked
from kitward.price_elasticity_measure import entry as _entry
from kitward.price_elasticity_measure import evaluation as _evaluation
from kitward.price_elasticity_measure import percent as _percent
from kitward.price_elasticity_measure import revenue_events as _revenue_events
from kitward.price_elasticity_measure import rounded as _rounded
from kitward.price_elasticity_measure import side as _side
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code, require_int

__all__ = [
    "Instant",
    "_booked",
    "_evaluation",
    "_percent",
    "_revenue_events",
    "_rounded",
    "elasticity_report",
    "elasticity_rows",
    "rate_change_impact",
]


def elasticity_report(
    store: Store,
    *,
    window_days: int = 30,
    as_of: Instant | None = None,
    asset_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Before/after impact of every recorded rate change. Read-only.

    Entries are chronological; ``limit`` caps entries after
    sorting while the summary covers every change in scope.
    """
    window = require_int(window_days, field="window_days", minimum=1, maximum=_MAX_WINDOW_DAYS)
    cap = (
        require_int(limit, field="limit", minimum=1, maximum=_MAX_LIMIT)
        if limit is not None
        else None
    )
    moment = _evaluation(as_of)
    assets = _assets(store, asset_code, category_code)
    changes_by_asset = _changes_by_asset(store, assets)
    changed_assets = [a for a in assets if changes_by_asset[int(a["id"])]]
    sound = [a for a in changed_assets if _history_sound(a, changes_by_asset[int(a["id"])])]
    excluded = [
        str(a["code"])
        for a in changed_assets
        if not _history_sound(a, changes_by_asset[int(a["id"])])
    ]
    span = timedelta(days=window)
    instants = [
        parse_instant(str(c["changed_at"]), field="changed_at")
        for a in sound
        for c in changes_by_asset[int(a["id"])]
    ]
    asset_ids = [int(a["id"]) for a in sound]
    if instants:
        load_start = min(instants) - span
        load_end = max(min(max(instants) + span, moment), min(instants))
    else:
        load_start = load_end = moment
    intervals, line_starts = _booked(store, asset_ids, load_start, load_end)
    events = _revenue_events(store, asset_ids, load_start, load_end)
    entries: list[dict[str, Any]] = []
    for asset in sound:
        asset_id = int(asset["id"])
        changes = changes_by_asset[asset_id]
        registered = parse_instant(str(asset["created_at"]), field="created_at")
        for index, change in enumerate(changes):
            changed = parse_instant(str(change["changed_at"]), field="changed_at")
            previous = changes[index - 1]["changed_at"] if index else None
            following = changes[index + 1]["changed_at"] if index + 1 < len(changes) else None
            floor = parse_instant(str(previous), field="changed_at") if previous else registered
            ceiling = parse_instant(str(following), field="changed_at") if following else moment
            before_start = max(changed - span, registered, floor)
            after_end = max(min(changed + span, moment, ceiling), changed)
            data = (intervals[asset_id], line_starts[asset_id], events[asset_id])
            before = _side(before_start, changed, *data, complete=changed - before_start == span)
            after = _side(changed, after_end, *data, complete=after_end - changed == span)
            entries.append(_entry(asset, change, before, after))
    entries.sort(key=lambda e: (str(e["changed_at"]), str(e["asset_code"])))
    measured = [v for v in (e.pop("_elasticity_exact") for e in entries) if v is not None]
    classifications = dict(Counter(str(e["classification"]) for e in entries))
    revenue_before = sum(int(e["before"]["revenue_cents"]) for e in entries)
    revenue_after = sum(int(e["after"]["revenue_cents"]) for e in entries)
    summary: dict[str, Any] = {
        "change_count": len(entries),
        "asset_count": len({str(e["asset_code"]) for e in entries}),
        "increase_count": sum(1 for e in entries if e["direction"] == "increase"),
        "decrease_count": sum(1 for e in entries if e["direction"] == "decrease"),
        "measured_count": len(measured),
        "mean_elasticity": _rounded(sum(measured, Fraction(0)) / len(measured))
        if measured
        else None,
        "classifications": classifications,
        # Sums of measured windows, which may overlap between
        # neighbouring changes or assets: not fleet revenue.
        "revenue_before_cents": revenue_before,
        "revenue_after_cents": revenue_after,
        "revenue_change_cents": revenue_after - revenue_before,
    }
    return {
        "as_of": format_instant(moment),
        "window_days": window,
        "asset_code": asset_code,
        "category_code": category_code,
        "changes": entries[:cap] if cap is not None else entries,
        "truncated": cap is not None and len(entries) > cap,
        "excluded_asset_codes": excluded,
        "summary": summary,
    }


def rate_change_impact(
    store: Store,
    asset_code: str,
    *,
    change_id: int | None = None,
    window_days: int = 30,
    as_of: Instant | None = None,
) -> dict[str, Any]:
    """Before/after impact for one asset's rate changes. Read-only.

    With ``change_id`` only that change is measured; no recorded
    change answers empty; a drifted history is refused.
    """
    code = require_code(asset_code, field="asset_code")
    wanted = require_int(change_id, field="change_id", minimum=1) if change_id is not None else None
    report = elasticity_report(store, window_days=window_days, as_of=as_of, asset_code=code)
    if report["excluded_asset_codes"]:
        raise StateError(
            f"rate history for asset {code!r} is unreadable or has drifted "
            "from the register; reconcile it before measuring impact",
            code="rate_history_corrupt",
        )
    if wanted is not None:
        selected = [e for e in report["changes"] if e["change_id"] == wanted]
        if not selected:
            raise NotFoundError(
                f"asset {code!r} has no recorded rate change {wanted}",
                code="rate_change_not_found",
            )
        report = {**report, "changes": selected}
    return report


def elasticity_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten an elasticity report to one row per rate change.

    Refuses mappings that did not come from :func:`elasticity_report`.
    """
    changes = report.get("changes") if isinstance(report, Mapping) else None
    if not isinstance(changes, list) or not all(
        isinstance(e, Mapping)
        and "change_id" in e
        and isinstance(e.get("before"), Mapping)
        and isinstance(e.get("after"), Mapping)
        for e in changes
    ):
        raise ValidationError("report did not come from elasticity_report", code="bad_report")
    keys = [
        "change_id",
        "asset_code",
        "depot_code",
        "category_code",
        "changed_at",
        "old_daily_rate_cents",
        "new_daily_rate_cents",
        "price_change_percent",
        "utilization_change_percent",
        "revenue_change_cents",
        "revenue_change_percent",
        "elasticity",
        "classification",
    ]
    return [
        {
            **{key: entry[key] for key in keys},
            "before_utilization_percent": entry["before"]["utilization_percent"],
            "after_utilization_percent": entry["after"]["utilization_percent"],
            "before_revenue_cents": entry["before"]["revenue_cents"],
            "after_revenue_cents": entry["after"]["revenue_cents"],
        }
        for entry in changes
    ]
