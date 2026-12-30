"""Asset health index: one exact composite score per asset.

Five measured components combine into a score from 0 to 100, worst
first. Every component is an exact rational; presentation rounds
half-up to two decimals and never feeds a band or ranking decision.

- **Inspection (25).** Latest inspection at or before ``as_of``: none
  or a failure earns nothing; a pass earns 25 inside half the
  trailing window, 15 inside the whole window, 5 when older.
- **Damage (20).** Trailing-window damage (start exclusive) is the
  larger of inspection and claim damage (assessed where known,
  claimed otherwise, rejected excluded), since one incident usually
  appears in both. ``20 * max(0, 1 - 2 * damage / replacement)``;
  zero replacement with damage earns nothing, ratio ``None``.
- **Service currency (20).** The asset meter interval and each
  active plan's time/meter intervals yield elapsed shares; the worst
  share ``r`` earns ``20 * max(0, 1 - r / 2)`` (due earns half,
  twice overdue nothing). No signal earns half: unknown is not
  current. Plans recorded after ``as_of`` are ignored.
- **Maintenance backlog (20).** Open orders recorded at or before
  ``as_of`` deduct 10 per missed start or overrun, 5 per on-time
  in-progress order, 2 per upcoming order, floored at zero.
- **Age (15).** ``15 * max(0, 1 - age / life)`` for nominal
  ``life_years`` (365-day years from in-service ``created_at``).

Bands: ``healthy`` from 85, ``watch`` from 70, ``at_risk`` from 50,
``critical`` below. Retired/lost assets are scored but not
``actionable``; critical and attention (below 70) worklists name
actionable assets only. Assets registered after ``as_of`` are
excluded and counted. Depot, category and claim status are current
register values. Read-only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.asset_health_index_cohort import load as _load
from kitward.asset_health_index_components import DAY_SECONDS as _DAY_SECONDS
from kitward.asset_health_index_components import YEAR_SECONDS as _YEAR_SECONDS
from kitward.asset_health_index_components import age_component as _age_component
from kitward.asset_health_index_components import backlog_component as _backlog_component
from kitward.asset_health_index_components import band as _band
from kitward.asset_health_index_components import damage_component as _damage_component
from kitward.asset_health_index_components import inspection_component as _inspection_component
from kitward.asset_health_index_components import present as _present
from kitward.asset_health_index_components import service_component as _service_component
from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import checked_report_assets as _checked_assets
from kitward.asset_report_support import registered_filter as _filter_code
from kitward.asset_report_support import report_asset_entry_fn as _report_asset_entry_fn
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = ["Instant", "asset_health", "health_report", "health_rows"]

Instant = datetime | str

DEFAULT_WINDOW_DAYS, DEFAULT_LIFE_YEARS = 365, 10
MAX_WINDOW_DAYS, MAX_LIFE_YEARS, MAX_LIMIT = 3650, 50, 1000
_ACTIONABLE = ("available", "maintenance")
_FRACTIONAL = re.compile(r"\.\d")


def _checked_instant(value: Instant | None, *, field: str) -> datetime:
    # parse_instant truncates fractional seconds in text; refuse first.
    if isinstance(value, str) and _FRACTIONAL.search(value):
        raise ValidationError(f"{field} must be a whole second", code="bad_time")
    return markers.stored_moment(value, field=field)


def health_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
    life_years: int = DEFAULT_LIFE_YEARS,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Score every selected asset's health, worst first. Read-only.

    ``limit`` caps the ranked entries after ranking; totals, rollups
    and worklists always cover every selected asset.
    """
    moment = _checked_instant(as_of, field="as_of")
    window_days = _checked_int(window_days, field="window_days", maximum=MAX_WINDOW_DAYS)
    life_years = _checked_int(life_years, field="life_years", maximum=MAX_LIFE_YEARS)
    if limit is not None:
        limit = _checked_int(limit, field="limit", maximum=MAX_LIMIT)
    depot = _filter_code(store, "depots", depot_code, field="depot_code")
    category = _filter_code(store, "categories", category_code, field="category_code")
    cohort = _load(store, depot, category)
    assets, inspections, claims = cohort.assets, cohort.inspections, cohort.claims
    orders, plans = cohort.orders, cohort.plans
    window_seconds = window_days * _DAY_SECONDS
    life_seconds = life_years * _YEAR_SECONDS
    scored: list[tuple[dict[str, Any], Fraction]] = []
    excluded = 0
    for asset in assets:
        if parse_instant(str(asset["created_at"]), field="created_at") > moment:
            excluded += 1
            continue
        asset_id = int(asset["id"])
        seen_inspections = inspections.get(asset_id, [])
        parts = [
            ("inspection", 25, _inspection_component(seen_inspections, moment, window_seconds)),
            (
                "damage",
                20,
                _damage_component(
                    asset, seen_inspections, claims.get(asset_id, []), moment, window_days
                ),
            ),
            ("service", 20, _service_component(asset, plans.get(asset_id, []), moment)),
            ("maintenance", 20, _backlog_component(orders.get(asset_id, []), moment)),
            ("age", 15, _age_component(asset, moment, life_seconds)),
        ]
        score = sum((part[2][0] for part in parts), Fraction(0))
        entry: dict[str, Any] = {
            "asset_code": asset["code"],
            "name": asset["name"],
            "depot_code": asset["depot_code"],
            "category_code": asset["category_code"],
            "status": asset["status"],
            "actionable": asset["status"] in _ACTIONABLE,
            "health_score": _present(score),
            "band": _band(score),
            "components": {
                name: {"score": _present(value), "max": maximum}
                for name, maximum, (value, _detail, _reasons) in parts
            },
            "reasons": [reason for _n, _m, (_v, _d, reasons) in parts for reason in reasons],
        }
        for _name, _maximum, (_value, detail, _reasons) in parts:
            entry.update(detail)
        scored.append((entry, score))
    scored.sort(key=lambda item: (item[1], item[0]["asset_code"]))
    for rank, (entry, _score) in enumerate(scored, start=1):
        entry["rank"] = rank
    entries = [entry for entry, _score in scored]
    actionable = [(entry, score) for entry, score in scored if entry["actionable"]]

    def average(pairs: list[tuple[dict[str, Any], Fraction]]) -> float | None:
        if not pairs:
            return None
        return _present(sum((score for _e, score in pairs), Fraction(0)) / len(pairs))

    def median(pairs: list[tuple[dict[str, Any], Fraction]]) -> float | None:
        if not pairs:
            return None
        ordered = sorted(score for _e, score in pairs)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return _present(ordered[middle])
        return _present((ordered[middle - 1] + ordered[middle]) / 2)

    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[tuple[dict[str, Any], Fraction]]] = {}
        for pair in scored:
            groups.setdefault(str(pair[0][key]), []).append(pair)
        return [
            {
                key: name,
                "asset_count": len(group),
                "average_score": average(group),
                "actionable_count": sum(1 for entry, _s in group if entry["actionable"]),
                "critical_count": sum(
                    1 for entry, _s in group if entry["actionable"] and entry["band"] == "critical"
                ),
            }
            for name, group in sorted(groups.items())
        ]

    critical = [entry["asset_code"] for entry, _s in actionable if entry["band"] == "critical"]
    attention = [entry["asset_code"] for entry, score in actionable if score < 70]
    return {
        "as_of": format_instant(moment),
        "window_days": window_days,
        "life_years": life_years,
        "assets": entries[:limit] if limit is not None else entries,
        "asset_count": len(entries),
        "actionable_count": len(actionable),
        "average_score": average(scored),
        "actionable_average_score": average(actionable),
        "median_score": median(scored),
        "by_band": {
            band: sum(1 for entry in entries if entry["band"] == band)
            for band in ("healthy", "watch", "at_risk", "critical")
        },
        "critical": critical,
        "critical_count": len(critical),
        "attention": attention,
        "attention_count": len(attention),
        "past_life_count": sum(1 for entry in entries if entry["past_life"]),
        "service_due_count": sum(1 for entry in entries if entry["service_due"]),
        "maintenance_overdue_asset_count": sum(
            1 for entry in entries if entry["overdue_maintenance_orders"] > 0
        ),
        "by_depot": rollup("depot_code"),
        "by_category": rollup("category_code"),
        "by_status": rollup("status"),
        "excluded_not_in_service": excluded,
    }


asset_health = _report_asset_entry_fn(
    "asset_health",
    health_report,
    ("as_of", "window_days", "life_years"),
    "One asset's health entry, keeping its fleet rank (1 is worst).",
)


def health_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat per-asset rows for CSV/table rendering."""
    assets = _checked_assets(report, "a health report", ("asset_code", "components"))
    keys = (
        "rank",
        "asset_code",
        "depot_code",
        "category_code",
        "status",
        "actionable",
        "health_score",
        "band",
        "service_due",
        "overdue_maintenance_orders",
        "past_life",
    )
    rows = []
    for entry in assets:
        row = {key: entry[key] for key in keys}
        for name in ("inspection", "damage", "service", "maintenance", "age"):
            row[f"{name}_score"] = entry["components"][name]["score"]
        rows.append(row)
    return rows
