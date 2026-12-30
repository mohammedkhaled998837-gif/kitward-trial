"""Per-kit entry shaping for the kit damage trend report."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.asset_cancellation_trend import _total
from kitward.asset_late_trend import _trend
from kitward.category_demand_trend import _percent
from kitward.scoped_trend_support import kit_entry_head as _kit_entry_head
from kitward.scoped_trend_support import month_ints as _month_ints
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import rate_reasons_fn as _rate_reasons_fn

TREND_RENAMES = {  # shared trend engine speaks of late returns
    "late": "damaged",
    "late_rate_percent": "damage_rate_percent",
    "months_with_late": "months_with_damage",
    "longest_late_streak": "longest_damage_streak",
}


def trend_of(months: list[dict[str, Any]], labels: list[str]) -> dict[str, Any]:
    shim = [{"returns": m["returns"], "late": m["damaged"]} for m in months]
    raw = _trend(shim, labels)
    return {TREND_RENAMES.get(key, key): value for key, value in raw.items()}


reasons = _rate_reasons_fn(
    kit=True,
    tail_key="open_damaged",
    tail_label="open_damage",
    checks=lambda e, direction: (
        (direction in ("strong_worsening", "worsening"), "rate_worsening"),
        (direction in ("strong_improvement", "improving"), "rate_improving"),
        (int(e["damaged"]) == 0, "no_damage"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["returns"]) >= 4,
            "high_damage_rate",
        ),
        (int(e["severe"]) > 0, "severe_damage"),
        (int(e["credits_cents"]) < 0, "credits_present"),
        (int(e["gross_cents"]) > 0 and int(e["net_cents"]) == 0, "fully_credited"),
        (int(e["damaged"]) > 0 and int(e["claims"]) == 0, "no_claims"),
        (int(e["whole_returns"]) == 0, "never_whole"),
    ),
)


def kit_entries(
    kits: list[Mapping[str, Any]],
    components: dict[int, list[dict[str, Any]]],
    tallies: Mapping[int, list[dict[str, Any]]],
    open_damage: Mapping[int, Mapping[str, Any]],
    labels: list[str],
    fleet_damaged: int,
) -> list[dict[str, Any]]:
    """One shaped entry per kit, ranked by damaged then net then code."""
    entries: list[dict[str, Any]] = []
    for kit in kits:
        kit_id = int(kit["id"])
        members = components[kit_id]
        months = tallies[kit_id]
        trend = trend_of(months, labels)
        damaged = int(trend["damaged"])
        whole = _total(months, "whole")
        amounts = [int(amount) for month in months for amount in month["gross_shares"]]
        gross = _total(months, "gross_cents")
        entry: dict[str, Any] = {**_kit_entry_head(kit, members), "months_touched": len(labels)}
        entry.update(
            whole_returns=whole,
            partial_returns=int(trend["returns"]) - whole,
            whole_damaged=_total(months, "whole_damaged"),
            partial_damaged=damaged - _total(months, "whole_damaged"),
            undamaged=int(trend["returns"]) - damaged,
            share_of_damaged_percent=_percent(damaged, fleet_damaged),
            gross_cents=gross,
            mean_gross_cents=_per_unit(gross, damaged),
            max_gross_cents=max(amounts) if amounts else None,
            max_net_cents=max(int(month["max_net_cents"]) for month in months),
            **{
                key: _total(months, key)
                for key in (
                    "charges",
                    "credits_cents",
                    "net_cents",
                    "severe",
                    "claims",
                    "claimed_cents",
                )
            },
            customers=len(set().union(*(month["customers"] for month in months))),
            **open_damage[kit_id],
            **trend,
        )
        month_keys = [
            "returns",
            "whole",
            "damaged",
            "whole_damaged",
            "charges",
            "gross_cents",
            "credits_cents",
            "net_cents",
            "severe",
            "claims",
            "claimed_cents",
        ]
        entry["months"] = [
            {
                "label": labels[pos],
                **_month_ints(months[pos], month_keys),
                "partial": int(months[pos]["returns"]) - int(months[pos]["whole"]),
                "damage_rate_percent": _percent(
                    int(months[pos]["damaged"]), int(months[pos]["returns"])
                ),
                "customers": len(months[pos]["customers"]),
            }
            for pos in range(len(labels))
        ]
        entry["reasons"] = reasons(entry)
        entries.append(entry)
    return _rank_entries(
        entries, lambda e: (-int(e["damaged"]), -int(e["net_cents"]), e["kit_code"])
    )
