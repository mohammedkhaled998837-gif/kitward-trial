"""Kit charge trend: monthly charge composition per kit over time.

Read-only, half-open window ``[starts_at, ends_at)``. Distinct from the
revenue trend (net billed) and payment trend (cash): this reads *what
charges are made of* -- rental hire money against extras (late, damage,
cleaning, delivery, other, net of credits in those kinds), how often
charges land, and whether the extras burden is rising. A charge belongs
to its UTC creation month, split evenly across its rental's lines, the
sign-carrying remainder to the first line by depot then asset code.
Each line's share is attributed in full to every kit containing that
asset under the current register, so a shared component counts in each
of its kits and kit figures are kit-attributed, never a partition of
the window. Beside them, ``distinct_*`` counts each share on a kitted
asset once, ``unkitted_*`` the shares on assets in no kit, and
``unattributed_*`` line-less charges, so distinct plus unkitted plus
unattributed reconciles to every charge in the window, for each money
column alike. A charge touches a kit when any line names a component;
it is whole when its lines include every component, partial otherwise.
Charge counts are component incidences: a charge over two components
of one kit counts twice there, once in each whole/partial tally.

Positive shares are gross, negative credits; a zero share still counts
as an incidence. Months are zero-filled UTC calendar months; a partly
covered month is ``complete: False``, never scaled up. The trend is a
least-squares fit of monthly extras, exact fractions at two decimals;
direction compares slope with mean absolute extras (beyond 5%/month
``growing``/``declining``, else ``stable``), fewer than two charged
months is ``insufficient_data``, momentum compares halves. Every
registered kit appears, empty included; rows rank by extras, net,
code, a kit filter keeps the fleet rank and ``limit`` caps the list
only. Fleet months and totals always cover every kit.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import (
    _KINDS,
    _SUM_KEYS,
    _blank_month,
    _checked_moment,
    _decorate,
    _trend,
)
from kitward.asset_revenue_trend import _percent
from kitward.kit_charge_trend_cohort import aggregates as _aggregates
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import kind_fields as _kind_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import money_reasons as _money_reasons
from kitward.scoped_trend_support import month_sums as _month_sums
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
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
    ("charge_count",),
    beside_counts=("rental_count",),
    beside_prefixes=("distinct", "unkitted", "unattributed"),
)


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
        (
            bool(entry["charge_count"]) and not entry["whole_charge_count"],
            "never_whole",
        ),
        (bool(entry["empty"]), "empty"),
        (bool(entry["unrentable_components"]), "unrentable_component"),
    )


def kit_charge_trend_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    kit_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Monthly charge-composition trend per kit; read-only.

    Fractional, naive, offset-less or broken-tzinfo instants and
    reversed, empty or over-ten-year windows are refused. ``kit_code``
    lists only that kit at its fleet rank (unknown ``kit_not_found``);
    fleet months and totals always cover every kit, and ``limit``
    caps the list only.
    """
    win = _report_window(
        starts_at, ends_at, limit, kit_code, field="kit_code", moment_fn=_checked_moment
    )
    _start, _end, _checked_limit, wanted, start_text, end_text, segments = win
    kits, components, kits_of_asset = _checked_kit_components(store, wanted)
    data = _aggregates(store, start_text, end_text, segments, components, kits_of_asset)
    entries: list[dict[str, Any]] = []
    for kit, kit_id, months in _entity_month_rows(
        kits,
        data,
        segments,
        _blank_month,
        ("whole_charge_count", "partial_charge_count"),
    ):
        members = components[kit_id]
        kit_kinds = data["kinds"].get(kit_id, dict.fromkeys(_KINDS, 0))
        kit_counts = data["kind_counts"].get(kit_id, dict.fromkeys(_KINDS, 0))
        entries.append(
            dict(
                **_kit_entry_head(kit, members),
                months=months,
                rental_count=len(data["kit_rentals"].get(kit_id, set())),
                customer_count=len(data["kit_customers"].get(kit_id, set())),
                whole_charge_count=sum(int(m["whole_charge_count"]) for m in months),
                partial_charge_count=sum(int(m["partial_charge_count"]) for m in months),
                **_month_sums(months, _SUM_KEYS),
                **_kind_fields(kit_kinds, _KINDS[1:], "cents"),
                **_kind_fields(kit_counts, _KINDS, "charge_count"),
            )
        )

    fleet_months = _fleet_months(entries, data, segments, beside=data)
    attributed_extras = [int(fleet["extras_cents"]) for fleet in fleet_months]
    total_extras = sum(attributed_extras)
    for entry in entries:
        _decorate(entry["months"], attributed_extras)
        for month in entry["months"]:
            month["share_of_attributed_extras_percent"] = month.pop("share_of_scope_extras_percent")
        entry.update(_trend(entry["months"]))
        gross, net = int(entry["gross_charges_cents"]), int(entry["net_charges_cents"])
        extras = int(entry["extras_cents"])
        entry["share_of_attributed_extras_percent"] = _percent(extras, total_extras)
        entry["credit_rate_percent"] = _percent(int(entry["credits_cents"]), gross)
        entry["extras_share_of_net_percent"] = _percent(extras, net)
        entry["rental_share_of_net_percent"] = _percent(int(entry["rental_cents"]), net)
        rentals, charges = int(entry["rental_count"]), int(entry["charge_count"])
        component_count = int(entry["components"])
        entry["net_per_rental_cents"] = _per_unit(net, rentals)
        entry["extras_per_rental_cents"] = _per_unit(extras, rentals)
        entry["net_per_charge_cents"] = _per_unit(net, charges)
        entry["charges_per_rental"] = _per_unit(charges, rentals)
        entry["extras_per_component_cents"] = _per_unit(extras, component_count)
        entry["reasons"] = _reasons(entry)
    _decorate(fleet_months, None)
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["extras_cents"]), -int(e["net_charges_cents"]), str(e["kit_code"])),
    )
    window = data["window"]
    totals = dict(
        **_totals_head("kit", entries, segments, "charge_count", empty=True),
        **_totals_sums(
            fleet_months,
            _SUM_KEYS,
            prefixes=("distinct", "unkitted", "unattributed"),
            window=window,
        ),
        **_kind_totals(entries, _KINDS[1:], "cents"),
        **_kind_totals(entries, _KINDS, "charge_count"),
        window_rental_count=data["window_rental_count"],
        direction_counts=_money_direction_counts(entries),
        highest_extras_kit=(
            str(ranked[0]["kit_code"]) if ranked and int(ranked[0]["extras_cents"]) > 0 else None
        ),
    )
    return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))


kit_charge_trend = _scoped_single_fn(kit_charge_trend_report, "kit", "kit_code")


kit_charge_trend_rows = _scoped_money_rows_fn("kit", "extras_cents", "kit_charge_trend_report")
