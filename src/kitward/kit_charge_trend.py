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

from datetime import datetime
from typing import Any

from kitward.asset_charge_trend import (
    _KINDS,
    _SUM_KEYS,
    _blank_month,
    _decorate,
    _trend,
)
from kitward.kit_charge_trend_cohort import aggregates as _aggregates
from kitward.kit_trend_report import MonthRows, TrendData
from kitward.kit_trend_report import decorate_entries as _decorate_entries
from kitward.kit_trend_report import kit_trend_report_fn as _kit_trend_report_fn
from kitward.scoped_trend_support import charge_entry_fields as _charge_entry_fields
from kitward.scoped_trend_support import kind_totals as _kind_totals
from kitward.scoped_trend_support import kit_entry_fn as _kit_entry_fn
from kitward.scoped_trend_support import money_direction_counts as _money_direction_counts
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums

Instant = datetime | str


_reasons = _reasons_fn(
    ("extras_rising", "extras_falling", "charge_count", "no_charges"),
    lambda e: (
        int(e["gross_charges_cents"]) > 0
        and int(e["credits_cents"]) * 10 > int(e["gross_charges_cents"]),
        "credits_heavy",
    ),
    lambda e: (
        int(e["net_charges_cents"]) > 0
        and int(e["extras_cents"]) * 2 > int(e["net_charges_cents"]),
        "extras_heavy",
    ),
    lambda e: (bool(e["damage_charge_count"]), "damage_present"),
    lambda e: (bool(e["late_charge_count"]), "late_present"),
    lambda e: (
        bool(e["charge_count"]) and not e["whole_charge_count"],
        "never_whole",
    ),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


_entry = _kit_entry_fn(
    counts=(("rental_count", "kit_rentals"), ("customer_count", "kit_customers")),
    whole=("whole_charge_count", "partial_charge_count"),
    sum_keys=_SUM_KEYS,
    kinds=(_KINDS, 1),
)


def _finish(
    entries: MonthRows, fleet_months: MonthRows, data: TrendData, segments: MonthRows, _extra: Any
) -> tuple[MonthRows, TrendData]:
    attributed_extras = [int(fleet["extras_cents"]) for fleet in fleet_months]
    total_extras = sum(attributed_extras)

    def _fill(entry: TrendData) -> None:
        _charge_entry_fields(
            entry, total_extras, share_key="share_of_attributed_extras_percent", per_component=True
        )

    _decorate_entries(
        entries, fleet_months, _decorate, _trend, attributed_extras, "extras", _reasons, _fill
    )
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
    return ranked, totals


_DOC = """Monthly charge-composition trend per kit; read-only.

    Fractional, naive, offset-less or broken-tzinfo instants and
    reversed, empty or over-ten-year windows are refused. ``kit_code``
    lists only that kit at its fleet rank (unknown ``kit_not_found``);
    fleet months and totals always cover every kit, and ``limit``
    caps the list only.
    """


kit_charge_trend_report, kit_charge_trend, kit_charge_trend_rows = _kit_trend_report_fn(
    "kit_charge_trend_report",
    _DOC,
    _blank_month,
    _SUM_KEYS,
    ("charge_count",),
    _entry,
    _finish,
    "extras_cents",
    fleet_kwargs=dict(
        beside_counts=("rental_count",), beside_prefixes=("distinct", "unkitted", "unattributed")
    ),
    aggregates=_aggregates,
    defaults=("whole_charge_count", "partial_charge_count"),
    beside="data",
)
