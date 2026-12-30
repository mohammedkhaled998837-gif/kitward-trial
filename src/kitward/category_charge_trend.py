"""Category charge trend: monthly charge composition per category.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
revenue trend (net billed) and payment trend (cash): this reads *what
each category's charges are made of* -- rental hire money against
extras (late, damage, cleaning, delivery, other, net of credits in
those kinds), how often charges land, and whether the extras burden
is rising. A charge belongs to its UTC creation month, split evenly
across its rental's lines, the sign-carrying remainder to the first
line by depot then asset code; each line's share lands in the asset's
category, so a mixed hire charges both categories. Positive shares
are gross, negative credits; a zero share still counts as an
incidence. Line-less charges are unattributed, never guessed.
Category/depot are current register values; a depot filter narrows
scope to lines homed there, a category filter lists only that
category at fleet rank. Every category appears, empty included.

Months are zero-filled; a partly covered month is ``complete: False``,
never scaled. The trend is a least-squares fit of monthly extras,
exact fractions at two decimals; direction compares slope with mean
absolute extras (beyond 5%/month ``growing``/``declining``, else
``stable``), fewer than two charged months is ``insufficient_data``,
momentum compares halves. Rows rank by extras, net, code; ``limit``
caps the list only. Money reconciles exactly: scope + unattributed +
out-of-scope equals every window charge. Scope charge counts are line
incidences; the window count is charge rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import (
    _blank_month,
    _checked_moment,
    _decorate,
    _trend,
)
from kitward.category_charge_trend_cohort import KINDS as _KINDS
from kitward.category_charge_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.category_charge_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import category_entry_head as _category_entry_head
from kitward.scoped_trend_support import category_register as _category_register
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import require_known_code as _require_known_code
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.trend_support import percent as _percent
from kitward.trend_support import require_filter as _require_filter

Instant = datetime | str

__all__ = [
    "Instant",
    "category_charge_trend",
    "category_charge_trend_report",
    "category_charge_trend_rows",
]

_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "category", ("charge_count",))


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    gross, net = int(entry["gross_charges_cents"]), int(entry["net_charges_cents"])
    return _money_reasons(
        entry,
        ("extras_rising", "extras_falling", "charge_count", "no_charges"),
        (gross > 0 and int(entry["credits_cents"]) * 10 > gross, "credits_heavy"),
        (net > 0 and int(entry["extras_cents"]) * 2 > net, "extras_heavy"),
        (bool(entry["damage_charge_count"]), "damage_present"),
        (bool(entry["late_charge_count"]), "late_present"),
        (bool(entry["retired_asset_charged"]), "retired_asset_charges"),
        (not entry["registered_asset_count"], "empty_category"),
    )


def category_charge_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    category_code: str | None = None,
    depot_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly charge-composition trend per category; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    _start, _end, checked_limit, wanted, start_text, end_text, segments = _report_window(
        starts_at, ends_at, limit, category_code, field="category_code", moment_fn=_checked_moment
    )
    depot = _require_filter(store, depot_code, field="depot")
    categories = _category_register(store)
    _require_known_code(
        categories, wanted, message=f"category {wanted!r} does not exist", code="category_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, depot)
    monthly: dict[tuple[int, str], dict[str, Any]] = data["monthly"]
    entries: list[dict[str, Any]] = []
    for category in categories:
        category_id = int(category["id"])
        months = []
        for segment in segments:
            month = dict(monthly.get((category_id, str(segment["month"]))) or _blank_month(segment))
            month.setdefault("asset_count", 0)
            months.append(month)
        cat_kinds = data["kinds"].get(category_id, dict.fromkeys(_KINDS, 0))
        cat_counts = data["kind_counts"].get(category_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_category_entry_head(category),
                retired_asset_charged=category_id in data["retired_charged"],
                months=months,
                rental_count=len(data["category_rentals"].get(category_id, set())),
                charged_asset_count=len(data["category_assets"].get(category_id, set())),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(cat_kinds, _KINDS[1:], "cents"),
                **_kind_fields(cat_counts, _KINDS, "charge_count"),
            )
        )
    fleet_months = _fleet_months(entries, data, segments)
    scope_extras = [int(fleet["extras_cents"]) for fleet in fleet_months]
    total_extras = sum(scope_extras)
    for entry in entries:
        _decorate(entry["months"], scope_extras)
        entry.update(_trend(entry["months"]))
        gross, net = int(entry["gross_charges_cents"]), int(entry["net_charges_cents"])
        extras = int(entry["extras_cents"])
        entry["share_of_scope_extras_percent"] = _percent(extras, total_extras)
        entry["credit_rate_percent"] = _percent(int(entry["credits_cents"]), gross)
        entry["extras_share_of_net_percent"] = _percent(extras, net)
        entry["rental_share_of_net_percent"] = _percent(int(entry["rental_cents"]), net)
        rentals, charges = int(entry["rental_count"]), int(entry["charge_count"])
        entry["net_per_rental_cents"] = _per_unit(net, rentals)
        entry["extras_per_rental_cents"] = _per_unit(extras, rentals)
        entry["net_per_charge_cents"] = _per_unit(net, charges)
        entry["charges_per_rental"] = _per_unit(charges, rentals)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["extras_cents"]), -int(e["net_charges_cents"]), e["category_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "category", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        **_kind_totals(entries, _KINDS[1:], "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _scoped_report(
        ranked,
        code_key="category_code",
        wanted=wanted,
        limit=checked_limit,
        window=(start_text, end_text),
        months=(segments, fleet_months),
        totals=totals,
        head=dict(category_code=wanted, depot_code=depot),
        entries_key="categories",
    )


category_charge_trend = _scoped_single_fn(
    category_charge_trend_report,
    "category",
    "category_code",
    entries_key="categories",
)


category_charge_trend_rows = _scoped_money_rows_fn(
    "category", "extras_cents", "category_charge_trend_report", entries_key="categories"
)
