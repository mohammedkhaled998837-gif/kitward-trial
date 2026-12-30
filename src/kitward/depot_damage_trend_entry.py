"""Per-depot entry shaping for the depot damage trend report."""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_damage_trend import _trend
from kitward.category_demand_trend import _percent, _rounded
from kitward.depot_damage_trend_cohort import blank as _blank
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries

__all__ = ["depot_entries", "reasons"]


def reasons(entry: Mapping[str, Any]) -> list[str]:
    """Deterministic flags beside one depot's damage figures."""
    direction = str(entry["direction"])
    flags: list[str] = []
    if not entry["active"]:
        flags.append("inactive_depot")
    rentable = int(entry["rentable_assets"]) == 0 and entry["depot_code"] != "unattributed"
    if direction == "no_returns":
        flags.append("no_returns")
        if rentable:
            flags.append("no_rentable_assets")
    else:
        rate = entry["_exact_rate"]
        checks = (
            (direction in ("strong_worsening", "worsening"), "rate_worsening"),
            (direction in ("strong_improvement", "improving"), "rate_improving"),
            (int(entry["damaged"]) == 0, "no_damage"),
            (rate is not None and rate >= 25 and int(entry["returns"]) >= 4, "high_damage_rate"),
            (int(entry["severe"]) > 0, "severe_damage"),
            (int(entry["gross_cents"]) > 0 and int(entry["net_cents"]) <= 0, "fully_credited"),
            (int(entry["credits_cents"]) < 0 and int(entry["net_cents"]) > 0, "credits_present"),
            (rentable, "no_rentable_assets"),
        )
        flags += [name for applies, name in checks if applies]
    if int(entry["open_damaged"]) > 0:
        flags.append("open_damage")
    return flags


def depot_entries(
    shapes: list[dict[str, Any]],
    cohort: Mapping[str, list[dict[str, Any]]],
    open_damage: Mapping[str, dict[str, Any]],
    labels: list[str],
    fleet_damaged: int,
    fleet_net: int,
) -> list[dict[str, Any]]:
    """One shaped entry per depot shape, ranked by damaged then net."""
    entries: list[dict[str, Any]] = []
    for shape in shapes:
        code = str(shape["depot_code"])
        months = cohort.get(code, [_blank() for _ in labels])
        trend = _trend(months, labels)
        damaged = int(trend["damaged"])
        net = _total(months, "net_cents")
        entry: dict[str, Any] = {**shape, "months_touched": len(labels)}
        entry.update(
            charges=_total(months, "charges"),
            share_of_damaged_percent=_percent(damaged, fleet_damaged),
            share_of_net_percent=_percent(net, fleet_net) if fleet_net > 0 else None,
            gross_cents=_total(months, "gross_cents"),
            credits_cents=_total(months, "credits_cents"),
            net_cents=net,
            average_net_per_damaged_cents=_per_unit(net, damaged),
            average_net_per_return_cents=(
                _rounded(Fraction(net, int(trend["returns"]))) if trend["returns"] else None
            ),
            max_net_cents=max(int(month["max_net_cents"]) for month in months),
            severe=_total(months, "severe"),
            customers=len(set().union(*(month["customers"] for month in months))),
            assets=len(set().union(*(month["assets"] for month in months))),
            lines=_total(months, "lines"),
            **open_damage.get(code, {"open_damaged": 0, "open_net_cents": 0}),
            **trend,
        )
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], ("returns", "damaged")),
                "clean": int(months[pos]["returns"]) - int(months[pos]["damaged"]),
                "damage_rate_percent": _percent(
                    int(months[pos]["damaged"]), int(months[pos]["returns"])
                ),
                **_month_ints(
                    months[pos],
                    (
                        "charges",
                        "gross_cents",
                        "credits_cents",
                        "net_cents",
                        "max_net_cents",
                        "severe",
                    ),
                ),
                "customers": len(months[pos]["customers"]),
                "assets": len(months[pos]["assets"]),
                "lines": int(months[pos]["lines"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries,
        lambda entry: (-int(entry["damaged"]), -int(entry["net_cents"]), entry["depot_code"]),
    )
