"""Asset ageing entries: idle-clock shaping and group summaries.

The report module owns loading and assembly; this layer turns one
loaded asset row into its ageing entry and summarises a group of
entries, so the bucket, action and capital figures are defined once.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import evaluation_instant as evaluation_instant
from kitward.timeparse import format_instant, parse_instant
from kitward.trend_support import percent as percent
from kitward.trend_support import rounded as rounded

Instant = datetime | str

DAY_SECONDS = 86_400
MAX_LIMIT = 1000
MAX_STALE_DAYS = 3650
RENTABLE = ("available", "maintenance")
# (bucket, upper idle bound in days); dead is open-ended.
BUCKETS = (
    ("fresh", 30),
    ("ageing", 90),
    ("stale", 180),
    ("dormant", 365),
    ("dead", None),
)
BUCKET_NAMES = ("out_on_hire", "never_hired", *(name for name, _ in BUCKETS))
NEXT_BUCKET = {
    "fresh": "ageing",
    "ageing": "stale",
    "stale": "dormant",
    "dormant": "dead",
}


def bucket_for(idle_seconds: int) -> str:
    for name, bound_days in BUCKETS:
        if bound_days is None or idle_seconds <= bound_days * DAY_SECONDS:
            return name
    return "dead"  # pragma: no cover - the open bucket always matches


def action(bucket: str, stale: bool) -> str:
    if bucket == "never_hired":
        return "first_hire_push" if stale else "onboard"
    if bucket in ("dormant", "dead"):
        return "redeploy_or_dispose"
    if bucket == "stale":
        return "promote_or_transfer"
    if bucket == "ageing":
        return "watch"
    return "none"


def entry(row: dict[str, Any], as_of: datetime, stale_seconds: int) -> dict[str, Any]:
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    out = bool(row["out_on_hire"])
    hire_count = int(row["hire_count"])
    last_return = (
        None
        if row["last_return_at"] is None
        else parse_instant(str(row["last_return_at"]), field="last_return_at")
    )
    if out:
        basis, basis_at, idle_seconds = "out_on_hire", None, 0
        bucket = "out_on_hire"
    elif hire_count == 0:
        basis, basis_at = "in_service", in_service
        idle_seconds = int((as_of - in_service).total_seconds())
        bucket = "never_hired"
    else:
        # A checkout at or before as_of that is not still out returned
        # at or before as_of, so the last return always exists here.
        assert last_return is not None
        basis, basis_at = "last_return", last_return
        idle_seconds = int((as_of - last_return).total_seconds())
        bucket = bucket_for(idle_seconds)
    stale = not out and idle_seconds > stale_seconds
    next_bucket = NEXT_BUCKET.get(bucket)
    next_bucket_at = None
    if next_bucket is not None and basis_at is not None:
        bound_days = dict(BUCKETS)[bucket]
        assert bound_days is not None
        next_bucket_at = format_instant(basis_at + timedelta(days=bound_days, seconds=1))
    last_service = (
        None
        if row["last_service_at"] is None
        else parse_instant(str(row["last_service_at"]), field="last_service_at")
    )
    last_inspection = (
        None
        if row["last_inspection_at"] is None
        else parse_instant(str(row["last_inspection_at"]), field="last_inspection_at")
    )
    reasons = []
    if out:
        reasons.append("out_on_hire")
    if bucket == "never_hired":
        reasons.append("never_hired")
    if stale:
        reasons.append("stale")
    if bucket in ("dormant", "dead"):
        reasons.append(bucket)
    if row["status"] == "maintenance":
        reasons.append("in_maintenance")
    if last_service is None:
        reasons.append("no_service_record")
    if last_inspection is None:
        reasons.append("no_inspection_record")
    daily_rate = int(row["daily_rate_cents"])
    return {
        "asset_code": row["code"],
        "name": row["name"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
        "hire_count": hire_count,
        "completed_hire_count": int(row["completed_hire_count"]),
        "last_checkout_at": row["last_checkout_at"],
        "last_return_at": row["last_return_at"],
        "idle_basis": basis,
        "idle_seconds": idle_seconds,
        "idle_days": rounded(Fraction(idle_seconds, DAY_SECONDS)),
        "bucket": bucket,
        "stale": stale,
        "action": action(bucket, stale),
        "next_bucket": next_bucket,
        "next_bucket_at": next_bucket_at,
        "daily_rate_cents": daily_rate,
        "replacement_cents": int(row["replacement_cents"]),
        # Whole cents, half-up: a memo figure, but still money.
        "forgone_list_cents": (
            (2 * idle_seconds * daily_rate + DAY_SECONDS) // (2 * DAY_SECONDS) if not out else 0
        ),
        "last_service_at": row["last_service_at"],
        "days_since_service": (
            None
            if last_service is None
            else rounded(Fraction(int((as_of - last_service).total_seconds()), DAY_SECONDS))
        ),
        "last_inspection_at": row["last_inspection_at"],
        "last_inspection_result": row["last_inspection_result"],
        "days_since_inspection": (
            None
            if last_inspection is None
            else rounded(Fraction(int((as_of - last_inspection).total_seconds()), DAY_SECONDS))
        ),
        "reasons": reasons,
    }


def summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Count, idle and capital figures for one group of assets."""
    not_out = [entry for entry in entries if entry["bucket"] != "out_on_hire"]
    stale = [entry for entry in entries if entry["stale"]]
    idle = sorted(int(entry["idle_seconds"]) for entry in not_out)
    if idle:
        middle = len(idle) // 2
        median = (
            Fraction(idle[middle])
            if len(idle) % 2
            else Fraction(idle[middle - 1] + idle[middle], 2)
        )
        mean: Fraction | None = Fraction(sum(idle), len(idle))
    else:
        median = None
        mean = None
    return {
        "asset_count": len(entries),
        "out_on_hire_count": len(entries) - len(not_out),
        "never_hired_count": sum(1 for entry in entries if entry["bucket"] == "never_hired"),
        "stale_count": len(stale),
        "replacement_cents": sum(int(entry["replacement_cents"]) for entry in entries),
        "stale_replacement_cents": sum(int(entry["replacement_cents"]) for entry in stale),
        "mean_idle_days": None if mean is None else rounded(mean / DAY_SECONDS),
        "median_idle_days": None if median is None else rounded(median / DAY_SECONDS),
        "max_idle_days": None if not idle else rounded(Fraction(idle[-1], DAY_SECONDS)),
        "forgone_list_cents": sum(int(entry["forgone_list_cents"]) for entry in entries),
    }
