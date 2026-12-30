"""Aggregation sections for the transfer analytics report.

Pair, depot and live (in-transit aging, overdue) figures are all
aggregated here from the same selected transfer rows, so the sections
reconcile with each other and with the headline totals by
construction. In-transit age is scheduled age, measured from the
scheduled departure, because the transfers table records no actual
dispatch or receipt instant.
"""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kitward.store import Store
from kitward.timeparse import parse_instant
from kitward.transfers import TRANSFER_STATUSES

DAY_SECONDS = 86400

# In-transit scheduled-age buckets, in report order. Bounds are whole
# days of scheduled age: under_1_day is [0, 1), days_1_3 is [1, 3),
# and so on; a transfer dispatched ahead of its scheduled start has a
# negative age and lands in before_scheduled_start rather than being
# clamped into the first bucket.
AGING_BUCKETS = (
    "before_scheduled_start",
    "under_1_day",
    "days_1_3",
    "days_3_7",
    "days_7_30",
    "over_30_days",
)


def percent(part: int, whole: int) -> float:
    """Part as a percentage of a positive whole, two decimal places."""
    value = (Decimal(part * 100) / Decimal(whole)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(value)


def aging_bucket(age_seconds: int) -> str:
    if age_seconds < 0:
        return "before_scheduled_start"
    if age_seconds < DAY_SECONDS:
        return "under_1_day"
    if age_seconds < 3 * DAY_SECONDS:
        return "days_1_3"
    if age_seconds < 7 * DAY_SECONDS:
        return "days_3_7"
    if age_seconds < 30 * DAY_SECONDS:
        return "days_7_30"
    return "over_30_days"


def pair_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["from_depot_code"]), str(row["to_depot_code"]))
        pair = pairs.setdefault(
            key,
            {
                "from_depot_code": key[0],
                "to_depot_code": key[1],
                "total": 0,
                **{status: 0 for status in TRANSFER_STATUSES},
                "_assets": set(),
                "earliest_start": str(row["starts_at"]),
                "latest_end": str(row["ends_at"]),
            },
        )
        pair["total"] += 1
        pair[str(row["status"])] += 1
        pair["_assets"].add(str(row["asset_code"]))
        pair["earliest_start"] = min(pair["earliest_start"], str(row["starts_at"]))
        pair["latest_end"] = max(pair["latest_end"], str(row["ends_at"]))
    result: list[dict[str, Any]] = []
    for pair in pairs.values():
        assets = sorted(pair.pop("_assets"))
        result.append(
            {
                **pair,
                "distinct_assets": len(assets),
                "asset_codes": assets,
                "received_percent": percent(int(pair["received"]), int(pair["total"])),
                "cancelled_percent": percent(int(pair["cancelled"]), int(pair["total"])),
            }
        )
    result.sort(
        key=lambda pair: (-int(pair["total"]), pair["from_depot_code"], pair["to_depot_code"])
    )
    return result


def depot_rows(store: Store, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    depots: dict[str, dict[str, Any]] = {
        str(row["code"]): {
            "depot_code": str(row["code"]),
            "active": bool(row["active"]),
            "outbound_total": 0,
            "inbound_total": 0,
            "outbound_received": 0,
            "inbound_received": 0,
            "planned_out": 0,
            "planned_in": 0,
            "in_transit_out": 0,
            "in_transit_in": 0,
            "cancelled_out": 0,
            "cancelled_in": 0,
        }
        for row in store.fetch_all("SELECT code, active FROM depots ORDER BY code")
    }
    for row in rows:
        status = str(row["status"])
        origin = depots[str(row["from_depot_code"])]
        destination = depots[str(row["to_depot_code"])]
        origin["outbound_total"] += 1
        destination["inbound_total"] += 1
        if status == "received":
            origin["outbound_received"] += 1
            destination["inbound_received"] += 1
        else:
            origin[f"{status}_out"] += 1
            destination[f"{status}_in"] += 1
    result = []
    for depot in depots.values():
        result.append(
            {
                **depot,
                "net_received": int(depot["inbound_received"]) - int(depot["outbound_received"]),
            }
        )
    return result


def live_sections(
    rows: list[dict[str, Any]], as_of: datetime
) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    in_transit: list[dict[str, Any]] = []
    overdue: list[dict[str, Any]] = []
    buckets: dict[str, list[int]] = {bucket: [] for bucket in AGING_BUCKETS}
    for row in rows:
        status = str(row["status"])
        if status not in ("planned", "in_transit"):
            continue
        starts = parse_instant(str(row["starts_at"]), field="starts_at")
        ends = parse_instant(str(row["ends_at"]), field="ends_at")
        entry = {
            "transfer_id": int(row["id"]),
            "asset_code": str(row["asset_code"]),
            "from_depot_code": str(row["from_depot_code"]),
            "to_depot_code": str(row["to_depot_code"]),
            "starts_at": str(row["starts_at"]),
            "ends_at": str(row["ends_at"]),
            "status": status,
        }
        if status == "in_transit":
            age_seconds = int((as_of - starts).total_seconds())
            bucket = aging_bucket(age_seconds)
            buckets[bucket].append(int(row["id"]))
            in_transit.append(
                {
                    **entry,
                    "scheduled_age_seconds": age_seconds,
                    "scheduled_age_days": age_seconds // DAY_SECONDS,
                    "aging_bucket": bucket,
                    "overdue": ends < as_of,
                    "overdue_seconds": max(0, int((as_of - ends).total_seconds())),
                }
            )
            if ends < as_of:
                overdue.append(
                    {
                        **entry,
                        "reason": "arrival_overdue",
                        "overdue_since": str(row["ends_at"]),
                        "overdue_seconds": int((as_of - ends).total_seconds()),
                    }
                )
        elif starts < as_of:
            overdue.append(
                {
                    **entry,
                    "reason": "not_dispatched",
                    "overdue_since": str(row["starts_at"]),
                    "overdue_seconds": int((as_of - starts).total_seconds()),
                }
            )
    in_transit.sort(key=lambda item: (-int(item["scheduled_age_seconds"]), item["transfer_id"]))
    overdue.sort(key=lambda item: (-int(item["overdue_seconds"]), item["transfer_id"]))
    aging = {
        "buckets": [
            {"bucket": bucket, "count": len(buckets[bucket]), "transfer_ids": buckets[bucket]}
            for bucket in AGING_BUCKETS
        ],
        "in_transit_count": len(in_transit),
        "oldest_scheduled_age_seconds": (
            max(int(item["scheduled_age_seconds"]) for item in in_transit) if in_transit else None
        ),
    }
    return in_transit, aging, overdue
