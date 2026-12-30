"""Depot insurance trend: monthly cover and premium per depot.

Read-only over ``[starts_at, ends_at)``. Distinct from the asset
insurance trend (one row per machine): this follows each depot's
insurance month by month, so a site paying rising premiums for
thin cover is visible beside a site whose fleet is fully covered.
A policy lands at the depot its asset is currently homed at;
moving an asset moves its whole policy history with it, stated
rather than reconstructed. Premium and excess are a starting
cohort — money lands whole in the UTC start month, never
apportioned. Cover is measured exactly per asset:
``covered_seconds`` is policy windows intersected with each month
segment, and ``gap_seconds`` is the scoped assets' segment time
less that cover, so a depot with one covered and one bare asset
reads half covered, not covered. A policy that started before
the window contributes cover (and an expiry, if it ends inside)
but no premium here. Expiries cohort by UTC end month.

A category filter narrows scope to policies on assets in that
category (excluded beside scope as out-of-scope; gap then counts
only scoped assets); a depot filter lists only that depot at
fleet rank with fleet totals. Every depot appears, inactive and
asset-less included, zero-filled. Months are zero-filled,
partial months ``complete: False``, never scaled. The trend is
a least-squares fit of monthly premium cents; direction compares
slope with mean absolute premium (beyond 5%/month ``growing``/
``declining``, else ``stable``), under two starting months
``insufficient_data``. Rows rank by premium cents, policy count,
code; ``limit`` caps the list only.

Unreadable policy markers are counted beside the totals, never
listed as money or cover; the count is fleet-wide, not
window-filtered, because an unreadable marker has no
trustworthy window. Money and cover reconcile exactly: scope
plus out-of-scope equals every policy touching the window.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_insurance_trend import (
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _rates,
    _segment_seconds,
    _trend,
)
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.depot_insurance_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_single as _money_single
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "depot",
    ("policy_count",),
    bound_extra_keys=("insurer_count", "covered_asset_count", "active_asset_count"),
    scope_counts=(),
    entry_sum_keys=(),
    unattributed_keys=None,
)


def depot_insurance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly insurance trend per depot; read-only. Bad instants,
    reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only. A depot filter keeps
    fleet rank and fleet totals."""
    win = _report_window(starts_at, ends_at, limit, moment_fn=_checked_moment)
    start, end, _checked_limit, _wanted, _start_text, _end_text, segments = win
    depot = _require_filter(store, depot_code, field="depot")
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "asset_count")
    asset_rows = store.fetch_all(
        """
        SELECT a.code, d.code AS depot_code, c.code AS category_code
        FROM assets a JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        """
    )
    homes = {str(r["code"]): (str(r["depot_code"]), str(r["category_code"])) for r in asset_rows}
    scoped_counts: dict[str, int] = {}
    for depot_home, category_home in homes.values():
        if category is None or category_home == category:
            scoped_counts[depot_home] = scoped_counts.get(depot_home, 0) + 1
    data = _aggregates(store, start, end, segments, homes, category)
    entries: list[dict[str, Any]] = []
    for row, code, months in _entity_month_rows(
        depots,
        data,
        segments,
        _blank_month,
        ("covered_asset_count", "active_asset_count"),
        id_key="code",
    ):
        entries.append(
            dict(
                depot_code=code,
                name=str(row["name"]),
                active=bool(row["active"]),
                registered_asset_count=int(row["asset_count"]),
                scoped_asset_count=scoped_counts.get(code, 0),
                covered_asset_count=int(data["covered_assets"].get(code, 0)),
                covered_at_window_end_count=int(data["covered_at_end"].get(code, 0)),
                months=months,
                **_month_sums(months, ("insurer_count", *_SUM_KEYS)),
            )
        )

    fleet_months = _fleet_months(entries, data, segments)
    scope_premium = [int(fleet["premium_cents"]) for fleet in fleet_months]
    grand_premium = sum(scope_premium)
    for entry in entries:
        _decorate(entry["months"], segments, scope_premium)
        # Depot gap is scoped assets' time less cover, not one segment.
        for index, month in enumerate(entry["months"]):
            month["gap_seconds"] = int(entry["scoped_asset_count"]) * _segment_seconds(
                segments[index]
            ) - int(month["covered_seconds"])
            month.update(_rates(month))
        entry["gap_seconds"] = sum(int(m["gap_seconds"]) for m in entry["months"])
        entry.update(_trend(entry["months"]), **_rates(entry))
        entry["share_of_scope_premium_percent"] = _percent(
            int(entry["premium_cents"]), grand_premium
        )
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, segments, None)
    for index, fleet in enumerate(fleet_months):
        fleet["gap_seconds"] = sum(int(e["months"][index]["gap_seconds"]) for e in entries)
        fleet.update(_rates(fleet))
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["premium_cents"]), -int(e["policy_count"]), e["depot_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head("depot", entries, segments, "policy_count"),
        covered_asset_count=sum(int(entry["covered_asset_count"]) for entry in entries),
        gap_seconds=sum(int(entry["gap_seconds"]) for entry in entries),
        **_totals_sums(fleet_months, _SUM_KEYS, outside=outside, window=window),
        unreadable_records=data["unreadable_records"],
        direction_counts=direction_counts,
    )
    totals.update(_rates(totals))
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=depot, category_code=category),
        wanted=depot,
    )


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        ("premium_growing", "premium_declining", "policy_count", "no_cover"),
        (
            bool(entry["active"])
            and bool(entry["scoped_asset_count"])
            and bool(entry["gap_seconds"]),
            "coverage_gap_present",
        ),
        (bool(entry["expiring_count"]), "expiring_policies_present"),
        (bool(entry["zero_premium_count"]), "zero_premium_present"),
        (
            bool(entry["premium_cents"])
            and int(entry["excess_cents"]) > int(entry["premium_cents"]),
            "excess_exceeds_premium",
        ),
        (not entry["active"] and bool(entry["policy_count"]), "inactive_depot"),
        (not entry["registered_asset_count"], "empty_depot"),
        empty_check=(
            bool(entry["scoped_asset_count"])
            and not entry["policy_count"]
            and not entry["covered_seconds"],
            "no_cover",
        ),
    )


def depot_insurance_trend(
    store: Store, depot_code: str, starts_at: Instant, ends_at: Instant
) -> dict[str, Any]:
    """One depot's entry at fleet rank, with fleet months and totals."""
    return _money_single(depot_insurance_trend_report, store, starts_at, ends_at, depot_code)


depot_insurance_trend_rows = _scoped_rows_fn(
    "depot",
    "report did not come from depot_insurance_trend_report",
    required_entry_keys=("depot_code",),
    required_period_keys=("month", "premium_cents"),
)
