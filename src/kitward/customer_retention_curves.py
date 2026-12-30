"""Retention curve construction for customer cohorts.

The report module owns validation, register loading, and assembly;
this layer turns completed rentals into cohort curves and the
weighted by-offset curve over complete cells only.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from kitward.timeparse import parse_instant
from kitward.trend_support import percent as percent


def month_index(moment: datetime) -> int:
    return moment.year * 12 + moment.month - 1


def month_label(index: int) -> str:
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def month_start(index: int) -> datetime:
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=timezone.utc)


def cohort_rows(
    rentals: list[dict[str, Any]], moment: datetime
) -> tuple[list[dict[str, Any]], dict[str, set[int]]]:
    """Cohort curves plus each customer's active month indexes."""
    active_months: dict[str, set[int]] = {}
    # (cohort index, offset) -> [retained codes, rentals, spend]
    cells: dict[tuple[int, int], tuple[set[str], int, int]] = {}
    members: dict[int, set[str]] = {}
    cohort_of: dict[str, int] = {}
    for rental in rentals:
        code = str(rental["customer_code"])
        month = month_index(parse_instant(str(rental["checked_out_at"]), field="checked_out_at"))
        active_months.setdefault(code, set()).add(month)
        # Rentals arrive oldest first per customer, so the first one
        # seen fixes the cohort; later hires only fill cells.
        cohort = cohort_of.setdefault(code, month)
        members.setdefault(cohort, set()).add(code)
        retained, count, spend = cells.get((cohort, month - cohort), (set(), 0, 0))
        retained.add(code)
        cells[(cohort, month - cohort)] = (
            retained,
            count + 1,
            spend + int(rental["spend_cents"]),
        )

    current = month_index(moment)
    rows: list[dict[str, Any]] = []
    for cohort in sorted(members):
        codes = sorted(members[cohort])
        size = len(codes)
        repeat = sum(1 for code in codes if len(active_months[code]) >= 2)
        curve: list[dict[str, Any]] = []
        for offset in range(current - cohort + 1):
            retained, count, spend = cells.get((cohort, offset), (set(), 0, 0))
            curve.append(
                {
                    "offset": offset,
                    "period": month_label(cohort + offset),
                    "complete": month_start(cohort + offset + 1) <= moment,
                    "retained_customers": len(retained),
                    "retention_percent": percent(len(retained), size),
                    "rentals": count,
                    "spend_cents": spend,
                }
            )
        rows.append(
            {
                "cohort": month_label(cohort),
                "cohort_size": size,
                "customer_codes": codes,
                "repeat_customers": repeat,
                "repeat_rate_percent": percent(repeat, size),
                "rentals": sum(int(cell["rentals"]) for cell in curve),
                "spend_cents": sum(int(cell["spend_cents"]) for cell in curve),
                "cells": curve,
            }
        )
    return rows, active_months


def by_offset(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The weighted retention curve over complete cells only."""
    grouped: dict[int, dict[str, int]] = {}
    for row in rows:
        for cell in row["cells"]:
            if not cell["complete"]:
                continue
            bucket = grouped.setdefault(
                int(cell["offset"]),
                {"cohorts": 0, "customers": 0, "retained": 0, "rentals": 0, "spend": 0},
            )
            bucket["cohorts"] += 1
            bucket["customers"] += int(row["cohort_size"])
            bucket["retained"] += int(cell["retained_customers"])
            bucket["rentals"] += int(cell["rentals"])
            bucket["spend"] += int(cell["spend_cents"])
    return [
        {
            "offset": offset,
            "cohort_count": bucket["cohorts"],
            "cohort_customers": bucket["customers"],
            "retained_customers": bucket["retained"],
            "retention_percent": percent(bucket["retained"], bucket["customers"]),
            "rentals": bucket["rentals"],
            "spend_cents": bucket["spend"],
        }
        for offset, bucket in sorted(grouped.items())
    ]
