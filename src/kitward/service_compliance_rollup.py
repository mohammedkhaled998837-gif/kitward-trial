"""Rollup assembly for service compliance: assets, totals, groups.

Judged plan entries (see :mod:`kitward.service_compliance_judging`)
are folded into one card per in-service asset, fleet totals beside
the plan summary, and depot, category, and state groupings. The
report module owns validation, loading, plan judging, and the final
report shape; this layer only aggregates what it is handed, reading
the depot and category registers for the group rows.
"""

from __future__ import annotations

from typing import Any

from kitward.service_compliance_judging import STATE_RANK, STATES, WORKING, percent, plan_summary
from kitward.store import Store


def rollup(
    store: Store,
    entries: list[dict[str, Any]],
    in_service: list[dict[str, Any]],
    *,
    excluded: int,
    inactive: int,
    depot: str | None,
    category: str | None,
) -> dict[str, Any]:
    """Asset cards, totals, and groupings over judged plan entries."""
    plans_by_asset: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        plans_by_asset.setdefault(str(entry["asset_code"]), []).append(entry)
    asset_entries: list[dict[str, Any]] = []
    for asset in in_service:
        own = plans_by_asset.get(str(asset["code"]), [])
        working = asset["status"] in WORKING
        if not working:
            worst = "not_applicable"
        elif own:
            worst = min((str(entry["state"]) for entry in own), key=STATE_RANK.__getitem__)
        else:
            worst = "no_plan"
        interval = asset["service_interval_hours"]
        since = int(asset["meter_hours"]) - int(asset["last_service_meter"])
        meter_due = bool(working and interval is not None and since >= int(interval))
        asset_entries.append(
            {
                "asset_code": asset["code"],
                "name": asset["name"],
                "depot_code": asset["depot_code"],
                "category_code": asset["category_code"],
                "status": asset["status"],
                "active_plan_count": len(own),
                "worst_state": worst,
                "meter_hours": int(asset["meter_hours"]),
                "service_interval_hours": None if interval is None else int(interval),
                "hours_since_service": since if interval is not None else None,
                "meter_service_due": meter_due,
                "meter_overdue_hours": since - int(interval) if meter_due else 0,
            }
        )
    asset_rank = {**STATE_RANK, "no_plan": 3, "compliant": 4, "not_applicable": 5}
    asset_entries.sort(key=lambda e: (asset_rank[str(e["worst_state"])], str(e["asset_code"])))

    working_assets = [entry for entry in asset_entries if entry["status"] in WORKING]
    with_plan = [entry for entry in working_assets if int(entry["active_plan_count"]) > 0]
    meter_checked = [e for e in working_assets if e["service_interval_hours"] is not None]
    meter_due_assets = [entry for entry in meter_checked if entry["meter_service_due"]]
    totals = plan_summary(entries)
    judged = [entry for entry in entries if entry["state"] != "not_applicable"]
    upcoming = [str(e["due_at"]) for e in judged if e["state"] == "compliant" and e["due_at"]]
    action_required = [e for e in judged if e["state"] in ("overdue", "due_within_grace")]
    most_overdue = (
        entries[0]["asset_code"] if entries and entries[0]["state"] == "overdue" else None
    )
    totals.update(
        {
            "asset_count": len(asset_entries),
            "working_asset_count": len(working_assets),
            "retired_asset_count": sum(1 for e in asset_entries if e["status"] == "retired"),
            "lost_asset_count": sum(1 for entry in asset_entries if entry["status"] == "lost"),
            "excluded_not_in_service": excluded,
            "inactive_plan_count": inactive,
            "assets_with_plan_count": len(with_plan),
            "assets_without_plan_count": len(working_assets) - len(with_plan),
            "plan_coverage_percent": percent(len(with_plan), len(working_assets)),
            "meter_checked_asset_count": len(meter_checked),
            "meter_due_asset_count": len(meter_due_assets),
            "meter_compliance_percent": percent(
                len(meter_checked) - len(meter_due_assets), len(meter_checked)
            ),
            "action_required_count": len(action_required),
            "next_due_at": min(upcoming) if upcoming else None,
            "most_overdue_asset_code": most_overdue,
        }
    )

    by_depot = []
    for row in store.fetch_all("SELECT code, active FROM depots ORDER BY code"):
        if depot is not None and row["code"] != depot:
            continue
        group = [entry for entry in entries if entry["depot_code"] == row["code"]]
        summary = {"depot_code": row["code"], "active": bool(row["active"]), **plan_summary(group)}
        by_depot.append(summary)
    by_category = []
    for row in store.fetch_all("SELECT code FROM categories ORDER BY code"):
        if category is not None and row["code"] != category:
            continue
        group = [entry for entry in entries if entry["category_code"] == row["code"]]
        by_category.append({"category_code": row["code"], **plan_summary(group)})
    by_state = [
        {
            "state": state,
            "plan_count": sum(1 for entry in entries if entry["state"] == state),
            "share_percent": (
                percent(sum(1 for e in entries if e["state"] == state), len(judged))
                if state != "not_applicable"
                else None
            ),
        }
        for state in STATES
    ]

    return {
        "assets": asset_entries,
        "by_depot": by_depot,
        "by_category": by_category,
        "by_state": by_state,
        "totals": totals,
        "action_required": action_required,
    }
