"""Depot rebalance suggestions from upcoming demand and capacity.

The question is where the fleet should sit for the next stretch of
work, not where it happens to sit now. Demand is measured over a
half-open horizon ``[as_of, as_of + within_days)`` from ``confirmed``
and ``fulfilled`` reservation lines only; drafts, cancellations and
expiries never held an asset. Each line is clipped to the horizon and
attributed to the projected home depot of its asset (the destination
of its latest live transfer, exactly as :mod:`kitward.depot_capacity`
projects it), because that is where the asset will be when the work
starts. The weight of a depot for a category is its clipped demand in
asset-seconds; the peak concurrent demand is reported beside it.

For each category the whole projected fleet (``available`` plus
``maintenance`` assets; retired and lost hold no shelf space) is
allocated across the active depots in proportion to those weights,
by largest remainder with depot code breaking ties, so the targets
sum to the fleet exactly. A caller capacity limit caps a depot's
target and the capped excess is redistributed among the depots still
under their caps, again by weight; limits are the same mapping
:func:`kitward.depot_capacity.validate_limits` accepts, and an absent
limit is unlimited rather than invented. A depot with no demand in
the horizon targets zero: on this evidence its assets earn more
elsewhere. When a category has no demand anywhere there is nothing
to rebalance towards, so targets stay at current supply, capped by
any limit, and only over-capacity relief is suggested. Inactive
depots target zero and never receive; their fleet is surplus looking
for a home.

Need is ``target - supply`` when positive and surplus the reverse.
Suggestions pair the neediest recipient with the largest surplus
donor first (depot code breaks ties), category by category, and name
the specific assets to move. An asset is movable only when it is
``available``, has no live transfer already moving it, is not out on
an unreturned rental, and has no confirmed or fulfilled booking and
no scheduled or in-progress maintenance overlapping the horizon;
moving a booked asset would just move the shortage. Movable assets
are offered in code order. A donor whose surplus is partly booked
therefore suggests fewer moves than its surplus, and the remainder
stays visible in the row rather than being papered over. After
demand needs are met, a depot still over its capacity limit may
relieve into a depot with headroom even when that depot has no
demand need; those suggestions say so in their ``reason``.

Everything is exact integer arithmetic (asset-seconds, largest
remainder) and only reported asset-days and shares are rounded,
half-up. The report is read-only: it suggests transfers, it does not
plan them.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.depot_transfer_suggestions_allocation import allocate as _allocate
from kitward.depot_transfer_suggestions_allocation import checked_limits as _checked_limits
from kitward.depot_transfer_suggestions_allocation import rounded as _rounded
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.transfer_suggestions_data import _demand, _fleet, _movable

Instant = datetime | str


def transfer_suggestions(
    store: Store,
    *,
    as_of: Instant | None = None,
    within_days: int = 14,
    limits: Mapping[str, Mapping[str, int]] | None = None,
) -> dict[str, Any]:
    """Suggested inter-depot moves for the coming ``within_days``.

    See the module docstring for the demand measure, the allocation
    rule and what makes an asset movable. ``limits`` is the optional
    caller capacity mapping; without it no depot is capped.
    Read-only.
    """
    if isinstance(within_days, bool) or not isinstance(within_days, int):
        raise ValidationError("within_days must be a whole number", code="bad_int")
    if within_days < 1 or within_days > 365:
        raise ValidationError("within_days must be between 1 and 365", code="bad_int")
    horizon_days = within_days
    start = markers.stored_moment(as_of, field="as_of")
    end = start + timedelta(days=horizon_days)
    checked_limits = _checked_limits(store, limits)

    depots = store.fetch_all("SELECT id, code, name, active FROM depots ORDER BY code")
    categories = store.fetch_all("SELECT id, code, name FROM categories ORDER BY code")
    fleet = _fleet(store)
    projected_depot = {
        int(row["id"]): int(row["to_depot_id"])
        if row["to_depot_id"] is not None
        else int(row["depot_id"])
        for row in fleet
    }
    demand = _demand(store, start, end, projected_depot)
    movable = _movable(store, start, end, fleet)

    supply: dict[tuple[int, int], int] = {}
    movable_codes: dict[tuple[int, int], list[str]] = {}
    for row in fleet:
        key = (projected_depot[int(row["id"])], int(row["category_id"]))
        supply[key] = supply.get(key, 0) + 1
        if int(row["id"]) in movable:
            movable_codes.setdefault(key, []).append(str(row["code"]))

    depot_order = [int(depot["id"]) for depot in depots]
    rows: dict[tuple[int, int], dict[str, Any]] = {}
    for category in categories:
        category_id = int(category["id"])
        total_supply = sum(supply.get((depot_id, category_id), 0) for depot_id in depot_order)
        weights = {
            int(depot["id"]): demand.get((int(depot["id"]), category_id), {}).get("seconds", 0)
            for depot in depots
            if depot["active"]
        }
        caps: dict[int, int | None] = {
            int(depot["id"]): checked_limits.get(str(depot["code"]), {}).get(str(category["code"]))
            for depot in depots
        }
        if sum(weights.values()) > 0:
            targets = _allocate(total_supply, weights, caps, depot_order)
        else:
            targets = {}
            for depot_id in depot_order:
                depot_supply = supply.get((depot_id, category_id), 0)
                cap = caps[depot_id]
                if depot_id not in weights:
                    targets[depot_id] = 0
                elif cap is None:
                    targets[depot_id] = depot_supply
                else:
                    targets[depot_id] = min(depot_supply, cap)
        total_weight = sum(weights.values())
        for depot in depots:
            depot_id = int(depot["id"])
            key = (depot_id, category_id)
            depot_supply = supply.get(key, 0)
            entry = demand.get(key, {"seconds": 0, "lines": 0, "peak": 0})
            limit = caps[depot_id]
            if (
                depot_supply == 0
                and entry["seconds"] == 0
                and limit is None
                and targets[depot_id] == 0
            ):
                continue
            target = targets[depot_id]
            rows[key] = {
                "depot_code": str(depot["code"]),
                "depot_active": bool(depot["active"]),
                "category_code": str(category["code"]),
                "supply": depot_supply,
                "limit": limit,
                "demand_lines": entry["lines"],
                "demand_asset_days": _rounded(Fraction(entry["seconds"], 86_400), "0.0001"),
                "demand_share_percent": (
                    _rounded(Fraction(entry["seconds"] * 100, total_weight), "0.01")
                    if total_weight > 0 and depot["active"]
                    else None
                ),
                "peak_demand": entry["peak"],
                "target": target,
                "need": max(0, target - depot_supply),
                "surplus": max(0, depot_supply - target),
                "over_limit_by": 0 if limit is None else max(0, depot_supply - limit),
                "headroom": None if limit is None else max(0, limit - depot_supply),
                "movable_codes": movable_codes.get(key, []),
                "suggested_in": 0,
                "suggested_out": 0,
            }

    suggestions: list[dict[str, Any]] = []
    for category in categories:
        category_code = str(category["code"])
        category_rows = [row for row in rows.values() if row["category_code"] == category_code]
        donors = sorted(
            (row for row in category_rows if row["surplus"] > 0),
            key=lambda row: (-row["surplus"], row["depot_code"]),
        )
        recipients = sorted(
            (row for row in category_rows if row["need"] > 0 and row["depot_active"]),
            key=lambda row: (-row["need"], row["depot_code"]),
        )
        # Demand needs first, then over-capacity relief into headroom.
        passes: list[tuple[list[dict[str, Any]], str]] = [
            (recipients, "demand_rebalance"),
            (
                sorted(
                    (
                        row
                        for row in category_rows
                        if row["depot_active"] and (row["headroom"] is None or row["headroom"] > 0)
                    ),
                    key=lambda row: row["depot_code"],
                ),
                "over_capacity_relief",
            ),
        ]
        for targets_list, reason in passes:
            for recipient in targets_list:
                room = recipient["need"] - recipient["suggested_in"]
                if reason == "over_capacity_relief":
                    room = (
                        1_000_000_000
                        if recipient["headroom"] is None
                        else recipient["headroom"] - recipient["suggested_in"]
                    )
                for donor in donors:
                    if room <= 0:
                        break
                    if donor is recipient:
                        continue
                    donor_room = donor["surplus"] - donor["suggested_out"]
                    if reason == "over_capacity_relief":
                        donor_room = min(
                            donor_room, donor["over_limit_by"] - donor["suggested_out"]
                        )
                    available_codes = donor["movable_codes"][donor["suggested_out"] :]
                    count = min(room, donor_room, len(available_codes))
                    if count <= 0:
                        continue
                    codes = available_codes[:count]
                    donor["suggested_out"] += count
                    recipient["suggested_in"] += count
                    room -= count
                    suggestions.append(
                        {
                            "category_code": category_code,
                            "from_depot": donor["depot_code"],
                            "to_depot": recipient["depot_code"],
                            "asset_codes": codes,
                            "count": count,
                            "reason": reason,
                            "donor_supply": donor["supply"],
                            "donor_surplus": donor["surplus"],
                            "recipient_supply": recipient["supply"],
                            "recipient_target": recipient["target"],
                            "recipient_need": recipient["need"],
                            "recipient_peak_demand": recipient["peak_demand"],
                        }
                    )

    depot_rows: list[dict[str, Any]] = []
    for depot in depots:
        depot_categories = [
            rows[(int(depot["id"]), int(category["id"]))]
            for category in categories
            if (int(depot["id"]), int(category["id"])) in rows
        ]
        for row in depot_categories:
            row["projected_after"] = row["supply"] + row["suggested_in"] - row["suggested_out"]
            row["remaining_need"] = row["need"] - row["suggested_in"]
            row["remaining_surplus"] = row["surplus"] - row["suggested_out"]
        depot_rows.append(
            {
                "depot_code": str(depot["code"]),
                "depot_name": str(depot["name"]),
                "depot_active": bool(depot["active"]),
                "categories": depot_categories,
            }
        )

    return {
        "as_of": format_instant(start),
        "horizon_end": format_instant(end),
        "within_days": horizon_days,
        "depots": depot_rows,
        "suggestions": suggestions,
        "totals": {
            "suggestion_count": len(suggestions),
            "assets_to_move": sum(item["count"] for item in suggestions),
            "total_need": sum(row["need"] for row in rows.values()),
            "total_surplus": sum(row["surplus"] for row in rows.values()),
            "remaining_need": sum(row["remaining_need"] for row in rows.values()),
            "remaining_surplus": sum(row["remaining_surplus"] for row in rows.values()),
        },
    }


def suggestion_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten suggestions to one row per suggested move.

    The flat shape renders directly as CSV or a table. A mapping that
    did not come from :func:`transfer_suggestions` is refused rather
    than guessed at.
    """
    suggestions = report.get("suggestions") if isinstance(report, Mapping) else None
    if not isinstance(suggestions, list):
        raise ValidationError("report must come from transfer_suggestions", code="bad_report")
    rows: list[dict[str, Any]] = []
    for item in suggestions:
        if not isinstance(item, Mapping) or not isinstance(item.get("asset_codes"), list):
            raise ValidationError("report must come from transfer_suggestions", code="bad_report")
        rows.append(
            {
                "category_code": item["category_code"],
                "from_depot": item["from_depot"],
                "to_depot": item["to_depot"],
                "asset_codes": ",".join(str(code) for code in item["asset_codes"]),
                "count": item["count"],
                "reason": item["reason"],
            }
        )
    return rows
