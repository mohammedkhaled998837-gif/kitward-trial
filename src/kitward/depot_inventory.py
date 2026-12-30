"""Depot inventory: what is physically where, depot by depot.

Stocktake compares a counted shelf against the register; fleet
availability answers what can go out. This is the inventory
position: for every depot, the assets homed there split by where
they physically are at ``as_of`` -- on hand, out on hire, or in
transit to another depot -- plus what is inbound, what is planned
to move, and the replacement value and daily-rate potential of
each pile. The three piles partition the homed fleet exactly, so
depot, category and fleet totals reconcile to the cent.

Home depot is the current register value (receiving a transfer
moves it); positions are judged by instants, so a past ``as_of``
reproduces that day's piles against today's homes, a documented
limit. An unreturned rental is out however far past its due
instant ``as_of`` sits, flagged overdue; a dispatched transfer is
in transit until received, however far past its planned end.
Retired/lost assets and assets registered after ``as_of`` are
excluded and counted beside the fleet. Read-only.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.depot_inventory_positions import maintenance_covering as _maintenance_covering
from kitward.depot_inventory_positions import positions as _positions
from kitward.depot_inventory_support import Instant
from kitward.depot_inventory_support import add as _add
from kitward.depot_inventory_support import blank_pile as _blank_pile
from kitward.depot_inventory_support import checked_limit as _checked_limit
from kitward.depot_inventory_support import depot_row as _depot_row
from kitward.depot_inventory_support import evaluation_instant as _evaluation_instant
from kitward.depot_inventory_support import percent as _percent
from kitward.depot_inventory_support import require_registered as _require_registered
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant

__all__ = ["Instant", "depot_inventory", "inventory_report", "inventory_rows"]

_RENTABLE = ("available", "maintenance")
_POSITIONS = ("on_hand", "out_on_hire", "in_transit_out")
_ROW_DROP = {"name", "active", "by_category", "reasons"}


def inventory_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Inventory position per depot at ``as_of``. Read-only.

    Depots are ranked by on-hand replacement value; every
    registered depot appears, zero-filled. ``limit`` caps the
    ranked asset list only; piles and totals cover everyone.
    """
    moment = _evaluation_instant(as_of)
    cap = _checked_limit(limit)
    depot_filter = (
        _require_registered(store, "depots", depot_code, field="depot_code")
        if depot_code is not None
        else None
    )
    category_filter = (
        _require_registered(store, "categories", category_code, field="category_code")
        if category_code is not None
        else None
    )
    positions = _positions(store, moment)
    in_maintenance = _maintenance_covering(store, moment)
    depots = {
        str(row["code"]): _depot_row(row)
        for row in store.fetch_all("SELECT code, name, active FROM depots ORDER BY code")
    }
    categories: dict[str, dict[str, Any]] = {
        str(row["code"]): {
            "code": str(row["code"]),
            "homed": _blank_pile(),
            "on_hand": _blank_pile(),
            "out_on_hire": _blank_pile(),
            "in_transit_out": _blank_pile(),
        }
        for row in store.fetch_all("SELECT code FROM categories ORDER BY code")
    }
    assets: list[dict[str, Any]] = []
    excluded = {"retired_lost_count": 0, "retired_lost_replacement_cents": 0}
    future = {"not_in_service_count": 0, "not_in_service_replacement_cents": 0}
    for row in store.fetch_all(
        "SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents, "
        "a.replacement_cents, a.created_at, d.code AS depot_code, "
        "c.code AS category_code FROM assets a "
        "JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id ORDER BY a.code"
    ):
        if category_filter is not None and str(row["category_code"]) != category_filter:
            continue
        created = parse_instant(str(row["created_at"]), field="created_at")
        if created > moment:
            future["not_in_service_count"] += 1
            future["not_in_service_replacement_cents"] += int(row["replacement_cents"])
            continue
        if str(row["status"]) not in _RENTABLE:
            excluded["retired_lost_count"] += 1
            excluded["retired_lost_replacement_cents"] += int(row["replacement_cents"])
            continue
        home = depots[str(row["depot_code"])]
        category = categories[str(row["category_code"])]
        found = positions.get(int(row["id"]), {"position": "on_hand"})
        position = str(found["position"])
        _add(home["homed"], row)
        _add(home[position], row)
        _add(category["homed"], row)
        _add(category[position], row)
        cell: dict[str, Any] = home["by_category"].setdefault(
            str(row["category_code"]),
            {"code": str(row["category_code"]), "homed": _blank_pile(), "on_hand": _blank_pile()},
        )
        _add(cell["homed"], row)
        reasons: list[str] = []
        if position == "on_hand":
            _add(cell["on_hand"], row)
            if str(row["status"]) == "maintenance" or int(row["id"]) in in_maintenance:
                _add(home["on_hand_maintenance"], row)
                reasons.append("in_maintenance")
            else:
                _add(home["on_hand_available"], row)
        elif position == "out_on_hire":
            if found.get("overdue"):
                home["overdue_out_count"] += 1
                reasons.append("overdue_return")
        else:
            # Inbound is counted at the destination depot, whose
            # homed pile does not include the asset yet.
            _add(depots[str(found["peer_depot"])]["inbound"], row)
            if found.get("overdue"):
                home["overdue_transit_count"] += 1
                reasons.append("overdue_transit")
        for move in found.get("planned_moves", []):
            _add(depots[move["from_depot"]]["planned_outbound"], row)
            _add(depots[move["to_depot"]]["planned_inbound"], row)
            reasons.append("planned_move")
        if depot_filter is None or str(row["depot_code"]) == depot_filter:
            assets.append(
                {
                    "code": str(row["code"]),
                    "name": str(row["name"]),
                    "depot_code": str(row["depot_code"]),
                    "category_code": str(row["category_code"]),
                    "status": str(row["status"]),
                    "position": position,
                    "peer_depot": found.get("peer_depot"),
                    "since": (format_instant(found["since"]) if found.get("since") else None),
                    "expected_back": (
                        format_instant(found["expected_back"])
                        if found.get("expected_back")
                        else None
                    ),
                    "overdue": bool(found.get("overdue", False)),
                    "replacement_cents": int(row["replacement_cents"]),
                    "daily_rate_cents": int(row["daily_rate_cents"]),
                    "reasons": reasons,
                }
            )
    depot_rows = sorted(
        depots.values(),
        key=lambda d: (-d["on_hand"]["replacement_cents"], d["code"]),
    )
    for rank, depot in enumerate(depot_rows, start=1):
        depot["rank"] = rank
        depot["on_hand_share_percent"] = _percent(
            depot["on_hand"]["count"], depot["homed"]["count"]
        )
        depot["by_category"] = sorted(depot["by_category"].values(), key=lambda c: c["code"])
        depot_reasons: list[str] = []
        if not depot["active"]:
            depot_reasons.append("inactive_depot")
        if depot["homed"]["count"] and not depot["on_hand"]["count"]:
            depot_reasons.append("shelf_empty")
        if depot["overdue_out_count"]:
            depot_reasons.append("overdue_returns")
        if depot["inbound"]["count"]:
            depot_reasons.append("inbound_in_transit")
        depot["reasons"] = depot_reasons
    if depot_filter is not None:
        depot_rows = [d for d in depot_rows if d["code"] == depot_filter]
    assets.sort(key=lambda a: (_POSITIONS.index(a["position"]), -a["replacement_cents"], a["code"]))
    totals = {name: _blank_pile() for name in ("homed", *_POSITIONS, "inbound")}
    totals["on_hand_available"] = _blank_pile()
    totals["on_hand_maintenance"] = _blank_pile()
    for depot in depots.values():
        for name in totals:
            for key in totals[name]:
                totals[name][key] += depot[name][key]
    return {
        "as_of": format_instant(moment),
        "depots": depot_rows,
        "categories": sorted(categories.values(), key=lambda c: c["code"]),
        "assets": assets[:cap] if cap is not None else assets,
        "asset_count": len(assets),
        "totals": {
            **totals,
            "on_hand_share_percent": _percent(totals["on_hand"]["count"], totals["homed"]["count"]),
            "overdue_out_count": sum(d["overdue_out_count"] for d in depots.values()),
            "overdue_transit_count": sum(d["overdue_transit_count"] for d in depots.values()),
            **excluded,
            **future,
        },
    }


def depot_inventory(
    store: Store, depot_code: str, *, as_of: Instant | None = None
) -> dict[str, Any]:
    """One depot's inventory row, keeping its fleet rank."""
    cleaned = _require_registered(store, "depots", depot_code, field="depot_code")
    report = inventory_report(store, as_of=as_of)
    row = next(d for d in report["depots"] if d["code"] == cleaned)
    return {
        **row,
        "as_of": report["as_of"],
        "fleet_on_hand_count": report["totals"]["on_hand"]["count"],
        "fleet_homed_count": report["totals"]["homed"]["count"],
        "assets": [a for a in report["assets"] if a["depot_code"] == cleaned],
    }


def inventory_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flat depot rows for CSV/table rendering."""
    if not isinstance(report, Mapping) or "depots" not in report:
        raise ValidationError("not an inventory report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for depot in report["depots"]:
        row = {key: value for key, value in depot.items() if key not in _ROW_DROP}
        for pile in (
            "homed",
            "on_hand",
            "out_on_hire",
            "in_transit_out",
            "inbound",
            "planned_inbound",
            "planned_outbound",
            "on_hand_available",
            "on_hand_maintenance",
        ):
            for key, value in depot[pile].items():
                row[f"{pile}_{key}"] = value
            del row[pile]
        rows.append(row)
    return rows
