"""Cost structure sections: the shaped views over loaded cost rows.

Split from :mod:`kitward.cost_structure` at the sections seam: the
component ranking with its concentration figure, the depot/category
rollups, the by-kind and per-asset maintenance views and the
monthly series, all shaped from rows the report has already loaded.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.cost_structure_support import COMPONENTS, UNATTRIBUTED, percent, rounded


def components(
    amounts: dict[str, int],
    counts: dict[str, int],
    total_cost: int,
    net: int,
    gross: int,
) -> tuple[list[dict[str, Any]], float | None]:
    """Ranked cost components beside their concentration (HHI)."""
    result: list[dict[str, Any]] = []
    for name in COMPONENTS:
        amount = amounts[name]
        result.append(
            {
                "component": name,
                "amount_cents": amount,
                "count": counts[name],
                "average_cents": (
                    None if counts[name] == 0 else rounded(Fraction(amount, counts[name]))
                ),
                "share_of_total_cost_percent": percent(amount, total_cost),
                "percent_of_net_revenue": percent(amount, net),
                "percent_of_gross_revenue": percent(amount, gross),
            }
        )
    result.sort(key=lambda entry: (-int(entry["amount_cents"]), str(entry["component"])))
    for rank, entry in enumerate(result, start=1):
        entry["rank"] = rank
    hhi = (
        None
        if total_cost <= 0
        else rounded(
            sum(
                (Fraction(amount * 100, total_cost) ** 2 for amount in amounts.values()),
                Fraction(0),
            )
        )
    )
    return result, hhi


def rollup(
    key: str,
    register: list[dict[str, Any]],
    maintenance_rows: list[dict[str, Any]],
    unattributed_total: int,
    total_cost: int,
) -> list[dict[str, Any]]:
    """Maintenance by depot or category, credits/write-offs unattributed."""
    rows: dict[str, dict[str, Any]] = {}
    for entry in register:
        rows[str(entry["code"])] = {
            f"{key}_code": entry["code"],
            "maintenance_cents": 0,
            "maintenance_orders": 0,
        }
    for row in maintenance_rows:
        bucket = rows.setdefault(
            str(row[f"{key}_code"]),
            {
                f"{key}_code": row[f"{key}_code"],
                "maintenance_cents": 0,
                "maintenance_orders": 0,
            },
        )
        bucket["maintenance_cents"] += int(row["cost"])
        bucket["maintenance_orders"] += 1
    result = []
    for code in sorted(rows):
        bucket = rows[code]
        result.append(
            {
                **bucket,
                "total_cost_cents": bucket["maintenance_cents"],
                "share_of_total_cost_percent": percent(
                    int(bucket["maintenance_cents"]), total_cost
                ),
            }
        )
    result.append(
        {
            f"{key}_code": UNATTRIBUTED,
            "maintenance_cents": 0,
            "maintenance_orders": 0,
            "total_cost_cents": unattributed_total,
            "share_of_total_cost_percent": percent(unattributed_total, total_cost),
        }
    )
    return result


def by_kind(
    maintenance_rows: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    total_cost: int,
) -> list[dict[str, Any]]:
    """Maintenance kinds and credit kinds ranked together by amount."""
    kind_totals: dict[str, dict[str, Any]] = {}
    for row in maintenance_rows:
        bucket = kind_totals.setdefault(
            str(row["kind"]),
            {"kind": row["kind"], "source": "maintenance", "amount_cents": 0, "count": 0},
        )
        bucket["amount_cents"] += int(row["cost"])
        bucket["count"] += 1
    for row in credit_rows:
        bucket = kind_totals.setdefault(
            f"credit:{row['kind']}",
            {"kind": row["kind"], "source": "credits", "amount_cents": 0, "count": 0},
        )
        bucket["amount_cents"] += int(row["magnitude"])
        bucket["count"] += 1
    result: list[dict[str, Any]] = sorted(
        kind_totals.values(),
        key=lambda entry: (-int(entry["amount_cents"]), str(entry["source"]), str(entry["kind"])),
    )
    for entry in result:
        entry["share_of_total_cost_percent"] = percent(int(entry["amount_cents"]), total_cost)
    return result


def assets(maintenance_rows: list[dict[str, Any]], maintenance: int) -> list[dict[str, Any]]:
    """Per-asset maintenance ranked by amount."""
    asset_totals: dict[str, dict[str, Any]] = {}
    for row in maintenance_rows:
        bucket = asset_totals.setdefault(
            str(row["asset_code"]),
            {
                "asset_code": row["asset_code"],
                "depot_code": row["depot_code"],
                "category_code": row["category_code"],
                "maintenance_cents": 0,
                "orders": 0,
            },
        )
        bucket["maintenance_cents"] += int(row["cost"])
        bucket["orders"] += 1
    result: list[dict[str, Any]] = sorted(
        asset_totals.values(),
        key=lambda entry: (-int(entry["maintenance_cents"]), str(entry["asset_code"])),
    )
    for rank, entry in enumerate(result, start=1):
        entry["rank"] = rank
        entry["share_of_maintenance_percent"] = percent(
            int(entry["maintenance_cents"]), maintenance
        )
        entry["average_order_cents"] = rounded(
            Fraction(int(entry["maintenance_cents"]), int(entry["orders"]))
        )
    return result


def by_month(
    month_labels: list[str],
    maintenance_rows: list[dict[str, Any]],
    writeoff_rows: list[dict[str, Any]],
    credit_rows: list[dict[str, Any]],
    total_cost: int,
) -> list[dict[str, Any]]:
    """Monthly cost series over the window's month labels."""
    monthly: dict[str, dict[str, int]] = {
        label: {"maintenance_cents": 0, "writeoff_cents": 0, "credits_cents": 0}
        for label in month_labels
    }
    for row in maintenance_rows:
        monthly[str(row["starts_at"])[:7]]["maintenance_cents"] += int(row["cost"])
    for row in writeoff_rows:
        monthly[str(row["created_at"])[:7]]["writeoff_cents"] += int(row["amount_cents"])
    for row in credit_rows:
        monthly[str(row["created_at"])[:7]]["credits_cents"] += int(row["magnitude"])
    return [
        {
            "month": label,
            **monthly[label],
            "total_cost_cents": sum(monthly[label].values()),
            "share_of_total_cost_percent": percent(sum(monthly[label].values()), total_cost),
        }
        for label in month_labels
    ]
