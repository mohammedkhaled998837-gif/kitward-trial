"""Depot charge trend: monthly charge composition per depot over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
revenue trend (net billed) and payment trend (cash): this reads *what
each depot's charges are made of* -- rental hire money against extras
(late, damage, cleaning, delivery, other, net of credits in those
kinds), how often charges land, and whether the extras burden is
rising. A charge belongs to its UTC creation month, split evenly
across its rental's lines, the sign-carrying remainder to the first
line by depot then asset code; each line's share lands at the depot
the asset is homed at, so a cross-depot hire charges both depots.
Positive shares are gross, negative credits; a zero share still counts
as an incidence. Line-less charges are unattributed, never guessed.
Depot/category are current register values; a category filter narrows
scope to lines in that category, a depot filter lists only that depot
at fleet rank. Every depot appears, inactive included.

Months are zero-filled; a partly covered month is ``complete: False``,
never scaled. The trend is a least-squares fit of monthly extras, exact
fractions at two decimals; direction compares slope with mean absolute
extras (beyond 5%/month ``growing``/``declining``, else ``stable``),
fewer than two charged months is ``insufficient_data``, momentum
compares halves. Rows rank by extras, net, code; ``limit`` caps the
list only. Money reconciles exactly: scope + unattributed +
out-of-scope equals every window charge. Scope charge counts are line
incidences; the window count is charge rows.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import (
    _blank_month,
    _decorate,
    _trend,
)
from kitward.depot_booking_trend_entry import registered_entry as _registered_entry
from kitward.depot_charge_trend_cohort import aggregates as _aggregates
from kitward.depot_trend_report import decorate_money_entries as _decorate_money_entries
from kitward.depot_trend_report import depot_trend_report_fn
from kitward.ledger_rows import CHARGE_KINDS as _KINDS
from kitward.scoped_trend_support import CHARGE_TREND_SUM_KEYS as _SUM_KEYS
from kitward.scoped_trend_support import charge_entry_fields as _charge_entry_fields
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.trend_support import CohortWindow as _CohortWindow

Instant = datetime | str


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
        (not entry["active"] and bool(entry["charge_count"]), "inactive_depot_charges"),
    )


def _entry(
    depot: Any, depot_id: Any, months: list[dict[str, Any]], data: dict[str, Any], _extra: Any
) -> dict[str, Any]:
    depot_kinds = data["kinds"].get(depot_id, dict.fromkeys(_KINDS, 0))
    depot_counts = data["kind_counts"].get(depot_id, dict.fromkeys(_KINDS, 0))
    return dict(
        **_registered_entry(depot, months, data, depot_id, "charged_asset_count"),
        **_month_sums(months, _SUM_KEYS),
        **_kind_fields(depot_kinds, _KINDS[1:], "cents"),
        **_kind_fields(depot_counts, _KINDS, "charge_count"),
    )


def _finish(
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    data: dict[str, Any],
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    def entry_fields(entry: dict[str, Any], total_extras: int) -> None:
        _charge_entry_fields(entry, total_extras, share_key="share_of_scope_extras_percent")

    _decorate_money_entries(
        entries,
        fleet_months,
        scope_key="extras_cents",
        decorate=_decorate,
        trend=_trend,
        entry_fields=entry_fields,
        reasons=_reasons,
    )
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["extras_cents"]), -int(e["net_charges_cents"]), e["depot_code"]),
    )
    totals = dict(
        **_totals_head(
            "depot", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=("unattributed",),
            outside=data["outside"],
            window=data["window"],
        ),
        **_kind_totals(entries, _KINDS[1:], "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
    )
    return ranked, totals


depot_charge_trend_report, depot_charge_trend, depot_charge_trend_rows = depot_trend_report_fn(
    name="depot_charge_trend_report",
    doc="Monthly charge-composition trend per depot; read-only. Bad "
    "instants, reversed/empty or >10-year windows and unknown filters "
    "refused; ``limit`` caps the list only.",
    blank_month=_blank_month,
    sum_keys=_SUM_KEYS,
    count_keys=("charge_count",),
    load=lambda store, win, category: (
        _aggregates(store, _CohortWindow(win[4], win[5], win[6]), category),
        None,
    ),
    entry=_entry,
    finish=_finish,
    rows_key="extras_cents",
    defaults=("asset_count",),
)
