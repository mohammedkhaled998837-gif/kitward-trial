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
    _checked_moment,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import (
    _percent,
    _require_filter,
)
from kitward.depot_charge_trend_cohort import KINDS as _KINDS
from kitward.depot_charge_trend_cohort import SUM_KEYS as _SUM_KEYS
from kitward.depot_charge_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import depot_entry_head as _depot_entry_head
from kitward.scoped_trend_support import depot_register as _depot_register
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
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
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store

Instant = datetime | str


_fleet_months = _scoped_fleet_months_fn(_blank_month, _SUM_KEYS, "depot", ("charge_count",))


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


def depot_charge_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly charge-composition trend per depot; read-only. Bad
    instants, reversed/empty or >10-year windows and unknown filters
    refused; ``limit`` caps the list only."""
    win = _report_window(
        starts_at, ends_at, limit, depot_code, field="depot_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    category = _require_filter(store, category_code, field="category")
    depots = _depot_register(store, "asset_count")
    _require_known_code(
        depots, wanted, message=f"depot {wanted!r} does not exist", code="depot_not_found"
    )
    data = _aggregates(store, start_text, end_text, segments, category)
    entries: list[dict[str, Any]] = []
    for depot, depot_id, months in _entity_month_rows(
        depots, data, segments, _blank_month, ("asset_count",)
    ):
        depot_kinds = data["kinds"].get(depot_id, dict.fromkeys(_KINDS, 0))
        depot_counts = data["kind_counts"].get(depot_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_depot_entry_head(depot),
                registered_asset_count=int(depot["asset_count"]),
                months=months,
                rental_count=len(data["depot_rentals"].get(depot_id, set())),
                charged_asset_count=len(data["depot_assets"].get(depot_id, set())),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(depot_kinds, _KINDS[1:], "cents"),
                **_kind_fields(depot_counts, _KINDS, "charge_count"),
            )
        )

    # Distinct rentals charged in scope, not line incidences.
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
        key=lambda e: (-int(e["extras_cents"]), -int(e["net_charges_cents"]), e["depot_code"]),
    )
    direction_counts = _money_direction_counts(entries)
    outside, window = data["outside"], data["window"]
    totals = dict(
        **_totals_head(
            "depot", entries, segments, "charge_count", ranked=ranked, top_key="charge_count"
        ),
        **_totals_sums(
            fleet_months, _SUM_KEYS, prefixes=("unattributed",), outside=outside, window=window
        ),
        **_kind_totals(entries, _KINDS[1:], "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=direction_counts,
    )
    return _trend_report(
        ranked,
        "depot",
        win,
        fleet_months,
        totals,
        head=dict(depot_code=wanted, category_code=category),
    )


depot_charge_trend = _scoped_single_fn(depot_charge_trend_report, "depot", "depot_code")


depot_charge_trend_rows = _scoped_money_rows_fn(
    "depot", "extras_cents", "depot_charge_trend_report"
)
