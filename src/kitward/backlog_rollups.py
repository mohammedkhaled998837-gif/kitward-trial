"""Rollups for the maintenance backlog report.

Split from kitward.maintenance_backlog at the aggregation seam.
"""

from __future__ import annotations

from typing import Any


def _rollup(entries: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for entry in entries:
        label = str(entry[key])
        row = grouped.setdefault(
            label,
            {
                key: label,
                "count": 0,
                "overdue_count": 0,
                "planned_cost_cents": 0,
                "max_priority_score": 0,
            },
        )
        row["count"] += 1
        row["overdue_count"] += (
            1
            if entry["overdue_seconds"]
            or entry["state"]
            in (
                "scheduled_overdue",
                "in_progress_overrun",
            )
            else 0
        )
        row["planned_cost_cents"] += int(entry["planned_cost_cents"])
        row["max_priority_score"] = max(
            int(row["max_priority_score"]), int(entry["priority_score"])
        )
    return sorted(grouped.values(), key=lambda row: (-int(row["count"]), str(row[key])))


def _group_totals(
    entries: list[dict[str, Any]], key: str, values: tuple[str, ...]
) -> dict[str, dict[str, int]]:
    return {
        value: {
            "count": sum(1 for entry in entries if entry[key] == value),
            "planned_cost_cents": sum(
                int(entry["planned_cost_cents"]) for entry in entries if entry[key] == value
            ),
        }
        for value in values
    }
