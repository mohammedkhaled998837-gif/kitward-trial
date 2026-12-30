"""Daily-rate suggestions from utilisation and measured elasticity.

For every rentable asset (retired/lost excluded and counted) this
read-only report measures the trailing ``window_days`` ending at
``as_of``, clipped at registration: merged booked seconds from
confirmed/fulfilled lines, and rental-kind charges attributed as
the revenue report attributes them (even line shares, remainder
cents to the first line by depot then asset code).

Where rate-change history measured an elasticity (see
:mod:`kitward.price_elasticity`) the suggestion is modelled: the
asset's own mean wins, else its category's. Candidates step by
five percent up to ``max_change_percent``, capped by sample size
(one change allows ten percent, two twenty, three or more the
full range). Projected utilisation is the observed share scaled
by ``1 + elasticity * change``, clamped to the window; projected
daily revenue is the rounded suggested rate times that share, in
exact fractions. The best candidate wins, ties break to the
smallest move. A non-negative (perverse) mean is ignored and
named; an extreme mean is capped at -5 for projection.

Without a usable elasticity the suggestion is directional only,
from utilisation against a 40-70 percent hold band, with no
projected figures invented. No bookings suggests a deeper cut, a
zero rate the category median, and under a week of effective
window is ``insufficient_data``. Nothing is written; seasonality,
snapshot rates, and current-register attribution limit what the
trailing window can say.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward import price_elasticity
from kitward.errors import NotFoundError, ValidationError
from kitward.price_elasticity import _booked, _evaluation, _percent, _revenue_events, _rounded
from kitward.price_optimization_entries import Row
from kitward.price_optimization_entries import cents as _cents
from kitward.price_optimization_entries import checked_int as _checked_int
from kitward.price_optimization_entries import entry as _entry
from kitward.price_optimization_entries import median as _median
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

Instant = datetime | str
Span = tuple[datetime, datetime]
_RENTABLE = ("available", "maintenance")
_ACTIONS = ("increase", "decrease", "hold", "set_rate", "insufficient_data")

__all__ = ["Instant", "price_optimization_report", "price_optimization_rows"]


def _assets(store: Store, depot_code: str | None, category_code: str | None) -> list[Row]:
    clauses: list[str] = []
    params: list[str] = []
    for field, code, table, alias, error_code in (
        ("depot_code", depot_code, "depots", "d", "depot_not_found"),
        ("category_code", category_code, "categories", "c", "category_not_found"),
    ):
        if code is None:
            continue
        cleaned = require_code(code, field=field)
        found = store.fetch_one(f"SELECT code FROM {table} WHERE code = ?", (cleaned,))  # noqa: S608
        if found is None:
            raise NotFoundError(f"{field} {cleaned!r} is not registered", code=error_code)
        clauses.append(f"{alias}.code = ?")
        params.append(cleaned)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    query = (
        "SELECT a.id, a.code, a.status, a.daily_rate_cents, a.created_at, "  # noqa: S608
        "d.code AS depot_code, c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id JOIN categories c ON c.id = a.category_id "
        f"{where} ORDER BY a.code"
    )
    return store.fetch_all(query, tuple(params))


def _elasticities(
    store: Store, assets: list[Row], *, window_days: int, as_of: datetime
) -> tuple[dict[str, tuple[Fraction, int]], dict[str, tuple[Fraction, int]], list[str]]:
    """Mean measured elasticity per asset/category, selected only.

    The elasticity report's two-decimal presentation is the model
    input, so a suggestion can be re-derived from that report.
    """
    report = price_elasticity.elasticity_report(store, window_days=window_days, as_of=as_of)
    category_of = {str(a["code"]): str(a["category_code"]) for a in assets}
    per_asset: dict[str, list[Fraction]] = {}
    per_category: dict[str, list[Fraction]] = {}
    for entry in report["changes"]:
        code = str(entry["asset_code"])
        if code not in category_of or entry["elasticity"] is None:
            continue
        value = Fraction(str(entry["elasticity"]))
        per_asset.setdefault(code, []).append(value)
        per_category.setdefault(category_of[code], []).append(value)

    def means(grouped: dict[str, list[Fraction]]) -> dict[str, tuple[Fraction, int]]:
        return {
            key: (sum(values, Fraction(0)) / len(values), len(values))
            for key, values in grouped.items()
        }

    excluded = [c for c in report["excluded_asset_codes"] if c in category_of]
    return means(per_asset), means(per_category), excluded


def _measure(
    asset: Row, start: datetime, end: datetime, intervals: list[Span]
) -> tuple[datetime, int, int, Fraction]:
    registered = parse_instant(str(asset["created_at"]), field="created_at")
    effective = max(start, registered)
    seconds = max(int((end - effective).total_seconds()), 0)
    booked = sum(
        int((min(e, end) - max(s, effective)).total_seconds())
        for s, e in intervals
        if min(e, end) > max(s, effective)
    )
    return effective, seconds, booked, Fraction(booked, seconds) if seconds else Fraction(0)


def price_optimization_report(
    store: Store,
    *,
    window_days: int = 90,
    elasticity_window_days: int = 30,
    max_change_percent: int = 30,
    as_of: Instant | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Rate suggestions for every rentable asset, best gain first.

    Read-only; ``limit`` caps the list, totals cover all selected.
    """
    window = _checked_int(window_days, field="window_days", minimum=7, maximum=3650)
    elasticity_window = _checked_int(
        elasticity_window_days, field="elasticity_window_days", minimum=1, maximum=3650
    )
    max_change = _checked_int(max_change_percent, field="max_change_percent", minimum=5, maximum=50)
    if max_change % 5:
        raise ValidationError("max_change_percent must step by five", code="bad_int")
    cap = _checked_int(limit, field="limit", minimum=1, maximum=1000) if limit is not None else None
    moment = _evaluation(as_of)
    start = moment - timedelta(days=window)
    assets = _assets(store, depot_code, category_code)
    rentable = [a for a in assets if a["status"] in _RENTABLE]
    selected = rentable
    asset_ids = [int(a["id"]) for a in selected]
    intervals, starts = _booked(store, asset_ids, start, moment)
    events = _revenue_events(store, asset_ids, start, moment)
    per_asset, per_category, excluded = _elasticities(
        store, rentable, window_days=elasticity_window, as_of=moment
    )
    measured = {int(a["id"]): _measure(a, start, moment, intervals[int(a["id"])]) for a in selected}
    medians: dict[str, Fraction] = {}
    for category in {str(a["category_code"]) for a in rentable}:
        peers = [a for a in rentable if a["category_code"] == category]
        medians[category] = _median([Fraction(int(a["daily_rate_cents"])) for a in peers])
    entries: list[Row] = []
    for asset in selected:
        code, category = str(asset["code"]), str(asset["category_code"])
        if code in per_asset:
            mean, sample = per_asset[code]
            elasticity: tuple[Fraction, int, str] | None = (mean, sample, "asset")
        elif category in per_category:
            mean, sample = per_category[category]
            elasticity = (mean, sample, "category")
        else:
            elasticity = None
        entries.append(
            _entry(
                asset,
                measured=measured[int(asset["id"])],
                end=moment,
                starts=starts[int(asset["id"])],
                events=events[int(asset["id"])],
                median_rate=medians.get(category, Fraction(0)),
                elasticity=elasticity,
                max_change=max_change,
            )
        )
    ranked = entries
    ranked.sort(
        key=lambda e: (
            -(e["_projected_exact"] - e["_baseline_exact"])
            if e["_projected_exact"] is not None
            else Fraction(1),
            -abs(e["suggested_change_percent"] or 0),
            str(e["asset_code"]),
        )
    )
    for position, entry in enumerate(ranked, start=1):
        entry["rank"] = position
    actions = Counter(str(e["action"]) for e in ranked)
    modelled = [e for e in ranked if e["_projected_exact"] is not None]
    baseline_total = sum((e["_baseline_exact"] for e in modelled), Fraction(0))
    projected_total = sum((e["_projected_exact"] for e in modelled), Fraction(0))
    booked_total = sum(int(e["booked_seconds"]) for e in ranked)
    capacity_total = sum(int(e["effective_window_seconds"]) for e in ranked)
    changes = [
        int(e["suggested_change_percent"])
        for e in ranked
        if e["suggested_change_percent"] is not None
    ]
    totals: Row = dict(
        asset_count=len(ranked),
        excluded_not_rentable_count=len(assets) - len(rentable),
        actions={action: actions.get(action, 0) for action in _ACTIONS},
        booked_seconds=booked_total,
        capacity_seconds=capacity_total,
        utilization_percent=_percent(Fraction(booked_total), Fraction(capacity_total)),
        rental_revenue_cents=sum(int(e["rental_revenue_cents"]) for e in ranked),
        modelled_asset_count=len(modelled),
        baseline_projected_daily_revenue_cents=_cents(baseline_total),
        suggested_projected_daily_revenue_cents=_cents(projected_total),
        projected_gain_daily_cents=_cents(projected_total - baseline_total),
        projected_gain_percent=_percent(projected_total - baseline_total, baseline_total),
        mean_suggested_change_percent=(
            _rounded(Fraction(sum(changes), len(changes))) if changes else None
        ),
    )
    shown = ranked[:cap] if cap is not None else ranked
    for entry in entries:
        entry.pop("_baseline_exact")
        entry.pop("_projected_exact")
    return dict(
        as_of=format_instant(moment),
        window_days=window,
        elasticity_window_days=elasticity_window,
        max_change_percent=max_change,
        depot_code=depot_code,
        category_code=category_code,
        assets=shown,
        truncated=cap is not None and len(ranked) > cap,
        excluded_elasticity_asset_codes=excluded,
        totals=totals,
    )


def price_optimization_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per asset for CSV/table.

    Refuses mappings that did not come from the report function.
    """
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or not all(
        isinstance(e, Mapping) and "asset_code" in e and "action" in e for e in assets
    ):
        raise ValidationError(
            "report did not come from price_optimization_report", code="bad_report"
        )
    keys = [
        "rank",
        "asset_code",
        "depot_code",
        "category_code",
        "status",
        "current_daily_rate_cents",
        "suggested_daily_rate_cents",
        "suggested_change_percent",
        "action",
        "confidence",
        "utilization_percent",
        "rental_revenue_cents",
        "elasticity",
        "elasticity_source",
        "projected_utilization_percent",
        "projected_gain_daily_cents",
        "projected_gain_percent",
    ]
    return [{key: entry[key] for key in keys} for entry in assets]
