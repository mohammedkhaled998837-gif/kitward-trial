"""Kit insurance trend: monthly cover and premium per kit.

Read-only over ``[starts_at, ends_at)``. Distinct from the asset
insurance trend (one row per machine): this follows each kit's
insurance month by month, so a bundle paying rising premiums for
thin cover is visible beside a bundle whose components are fully
covered. A policy lands in full in every kit containing its asset
under the current register, so a shared component counts in each
of its kits and kit figures are kit-attributed, never a partition
of the window. Premium and excess are a starting cohort — money
lands whole in the UTC start month, never apportioned. Cover is
measured exactly per component: ``covered_seconds`` is policy
windows intersected with each month segment, and ``gap_seconds``
is the components' segment time less that cover, so a kit with
one covered and one bare component reads half covered. A policy
that started before the window contributes cover (and an expiry,
if it ends inside) but no premium here. Expiries cohort by UTC
end month.

Beside the attributed figures, ``distinct_*`` counts each policy
on a kitted asset once and ``unkitted_*`` the policies on assets
in no kit; those two reconcile exactly to every policy touching
the window. Every kit appears, empty included, zero-filled; a
kit filter lists only that kit at fleet rank with fleet totals.
Months are zero-filled, partial months ``complete: False``, never
scaled. The trend is a least-squares fit of monthly premium
cents; direction compares slope with mean absolute premium
(beyond 5%/month ``growing``/``declining``, else ``stable``),
under two starting months ``insufficient_data``. Rows rank by
premium cents, policy count, code; ``limit`` caps the list only.

Unreadable policy markers are counted beside the totals, never
listed as money or cover; the count is fleet-wide, not
window-filtered, because an unreadable marker has no trustworthy
window.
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
from kitward.asset_revenue_trend import _percent
from kitward.kit_insurance_trend_cohort import PREFIXES as _PREFIXES
from kitward.kit_insurance_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_rows_fn as _scoped_rows_fn
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(
    _blank_month,
    _SUM_KEYS,
    "kit",
    ("policy_count",),
    bound_extra_keys=("insurer_count", "covered_asset_count", "active_asset_count"),
    beside_prefixes=_PREFIXES,
    beside_extra_keys=("insurer_count", "covered_asset_count", "active_asset_count"),
    active_first=True,
    beside_counts=(),
)


def kit_insurance_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly insurance trend per kit; read-only. Bad instants,
    reversed/empty or >10-year windows refused; a kit filter keeps
    fleet rank and fleet totals (unknown ``kit_not_found``);
    ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, kit_code, field="kit_code", moment_fn=_checked_moment
    )
    start, end, _checked_limit, wanted, _start_text, _end_text, segments = win
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    kits_of_code: dict[str, list[int]] = {}
    for kit_id, members in components.items():
        for member in members:
            kits_of_code.setdefault(str(member["asset_code"]), []).append(kit_id)
    asset_count = int(store.fetch_one("SELECT COUNT(*) AS n FROM assets")["n"])  # type: ignore[index]
    distinct_assets = len(kits_of_asset)
    beside_assets = {"distinct": distinct_assets, "unkitted": asset_count - distinct_assets}
    data = _aggregates(store, start, end, segments, kits_of_code)
    entries: list[dict[str, Any]] = []
    for kit, kit_id, months in _entity_month_rows(
        kits,
        data,
        segments,
        _blank_month,
        ("covered_asset_count", "active_asset_count"),
    ):
        members = components[kit_id]
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                covered_asset_count=int(data["covered_assets"].get(kit_id, 0)),
                covered_at_window_end_count=int(data["covered_at_end"].get(kit_id, 0)),
                months=months,
                **_month_sums(months, ("insurer_count", *_SUM_KEYS)),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data["beside"])
    attributed_premium = [int(fleet["premium_cents"]) for fleet in fleet_months]
    grand_premium = sum(attributed_premium)
    for entry in entries:
        _decorate(entry["months"], segments, attributed_premium)
        # Kit gap is components' time less cover, not one segment.
        for index, month in enumerate(entry["months"]):
            month["gap_seconds"] = int(entry["components"]) * _segment_seconds(
                segments[index]
            ) - int(month["covered_seconds"])
            month["share_of_attributed_premium_percent"] = month.pop(
                "share_of_scope_premium_percent"
            )
            month.update(_rates(month))
        entry["gap_seconds"] = sum(int(m["gap_seconds"]) for m in entry["months"])
        entry.update(_trend(entry["months"]), **_rates(entry))
        entry["share_of_attributed_premium_percent"] = _percent(
            int(entry["premium_cents"]), grand_premium
        )
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, segments, None)
    for index, fleet in enumerate(fleet_months):
        fleet["gap_seconds"] = sum(int(e["months"][index]["gap_seconds"]) for e in entries)
        fleet.update(_rates(fleet))
        for prefix in _PREFIXES:
            gap = beside_assets[prefix] * _segment_seconds(segments[index]) - int(
                fleet[f"{prefix}_covered_seconds"]
            )
            fleet[f"{prefix}_gap_seconds"] = gap
            beside_cell = {key: fleet[f"{prefix}_{key}"] for key in (*_SUM_KEYS, "gap_seconds")}
            fleet.update({f"{prefix}_{key}": value for key, value in _rates(beside_cell).items()})
    ranked = _rank_entries(
        entries,
        lambda e: (-int(e["premium_cents"]), -int(e["policy_count"]), e["kit_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "policy_count", empty=True),
        covered_asset_count=sum(int(entry["covered_asset_count"]) for entry in entries),
        gap_seconds=sum(int(entry["gap_seconds"]) for entry in entries),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=_PREFIXES,
            prefix_keys=(
                *_SUM_KEYS,
                "insurer_count",
                "covered_asset_count",
                "active_asset_count",
                "gap_seconds",
            ),
            between={
                f"{prefix}_covered_at_window_end_count": int(data["covered_at_end"].get(prefix, 0))
                for prefix in _PREFIXES
            },
            window=window,
        ),
        unreadable_records=data["unreadable_records"],
        direction_counts=direction_counts,
    )
    totals.update(_rates(totals))
    for prefix in _PREFIXES:
        beside_cell = {key: totals[f"{prefix}_{key}"] for key in (*_SUM_KEYS, "gap_seconds")}
        totals.update({f"{prefix}_{key}": value for key, value in _rates(beside_cell).items()})
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


def _reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags, in a fixed order, from exact figures."""
    return _money_reasons(
        entry,
        ("premium_growing", "premium_declining", "policy_count", "no_cover"),
        (bool(entry["components"]) and bool(entry["gap_seconds"]), "coverage_gap_present"),
        (bool(entry["expiring_count"]), "expiring_policies_present"),
        (bool(entry["zero_premium_count"]), "zero_premium_present"),
        (
            bool(entry["premium_cents"])
            and int(entry["excess_cents"]) > int(entry["premium_cents"]),
            "excess_exceeds_premium",
        ),
        (bool(entry["empty"]), "empty"),
        (bool(entry["unrentable_components"]), "unrentable_component"),
        empty_check=(
            bool(entry["components"])
            and not entry["policy_count"]
            and not entry["covered_seconds"],
            "no_cover",
        ),
    )


kit_insurance_trend = _scoped_single_fn(kit_insurance_trend_report, "kit", "kit_code")


kit_insurance_trend_rows = _scoped_rows_fn(
    "kit",
    "report did not come from kit_insurance_trend_report",
    required_entry_keys=("kit_code",),
    required_period_keys=("month", "premium_cents"),
)
