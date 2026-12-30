"""Asset ageing: how long rentable assets have sat without earning.

Chronological age lives in :mod:`kitward.asset_age_profile`; this is
the idle clock. Each rentable asset (``available`` or ``maintenance``)
is aged from its last completed hire's return instant to ``as_of``.
An asset out on hire at ``as_of`` is not idle at all, however long the
hire runs, and an asset with no checkout at or before ``as_of`` has
never hired: its idle clock runs from its in-service instant and the
bucket says so, rather than pretending a return happened.

Buckets split on exact idle seconds, upper bound inclusive:
``fresh`` up to 30 days, ``ageing`` to 90, ``stale`` to 180,
``dormant`` to 365 and ``dead`` beyond, beside ``out_on_hire`` and
``never_hired``. Exactly 90 idle days is ``ageing``, not ``stale``.
``stale_days`` is the caller's action threshold: an asset not out is
flagged ``stale`` once its idle time strictly exceeds it, and the
replacement value of flagged assets is the capital at risk.

``forgone_list_cents`` values idle time at the current list daily
rate: a memo of scale, never booked revenue. Service and inspection
recency ride beside the idle figures, because a dormant asset with
no service record differs from one kept ready. Retired and lost
assets are excluded and counted beside the fleet figures; a single
asset still answers for itself. Depot/category are current register
values. Read-only.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from kitward.asset_ageing_entries import BUCKET_NAMES as _BUCKET_NAMES
from kitward.asset_ageing_entries import DAY_SECONDS as _DAY_SECONDS
from kitward.asset_ageing_entries import MAX_LIMIT as _MAX_LIMIT
from kitward.asset_ageing_entries import MAX_STALE_DAYS as _MAX_STALE_DAYS
from kitward.asset_ageing_entries import RENTABLE as _RENTABLE
from kitward.asset_ageing_entries import Instant
from kitward.asset_ageing_entries import entry as _entry
from kitward.asset_ageing_entries import evaluation_instant as _evaluation_instant
from kitward.asset_ageing_entries import percent as _percent
from kitward.asset_ageing_entries import summary as _summary
from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import registered_filter as _registered_filter
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = ["Instant", "ageing_report", "ageing_rows", "asset_ageing"]


_SELECT = """
SELECT a.code, a.name, a.status, a.daily_rate_cents, a.replacement_cents,
       a.created_at, d.code AS depot_code, c.code AS category_code,
       (SELECT COUNT(*) FROM reservation_lines rl
          JOIN rentals r ON r.reservation_id = rl.reservation_id
         WHERE rl.asset_id = a.id AND r.checked_out_at <= ?) AS hire_count,
       (SELECT COUNT(*) FROM reservation_lines rl
          JOIN rentals r ON r.reservation_id = rl.reservation_id
         WHERE rl.asset_id = a.id AND r.returned_at IS NOT NULL
           AND r.returned_at <= ?) AS completed_hire_count,
       (SELECT MAX(r.checked_out_at) FROM reservation_lines rl
          JOIN rentals r ON r.reservation_id = rl.reservation_id
         WHERE rl.asset_id = a.id AND r.checked_out_at <= ?) AS last_checkout_at,
       (SELECT MAX(r.returned_at) FROM reservation_lines rl
          JOIN rentals r ON r.reservation_id = rl.reservation_id
         WHERE rl.asset_id = a.id AND r.returned_at IS NOT NULL
           AND r.returned_at <= ?) AS last_return_at,
       EXISTS (SELECT 1 FROM reservation_lines rl
          JOIN rentals r ON r.reservation_id = rl.reservation_id
         WHERE rl.asset_id = a.id AND r.checked_out_at <= ?
           AND (r.returned_at IS NULL OR r.returned_at > ?)) AS out_on_hire,
       (SELECT MAX(m.ends_at) FROM maintenance_orders m
         WHERE m.asset_id = a.id AND m.status = 'done'
           AND m.ends_at <= ?) AS last_service_at,
       (SELECT MAX(i.created_at) FROM inspections i
         WHERE i.asset_id = a.id AND i.created_at <= ?) AS last_inspection_at,
       (SELECT i.result FROM inspections i
         WHERE i.asset_id = a.id AND i.created_at <= ?
         ORDER BY i.created_at DESC, i.id DESC LIMIT 1) AS last_inspection_result
  FROM assets a
  JOIN depots d ON d.id = a.depot_id
  JOIN categories c ON c.id = a.category_id
"""


def _fetch(
    store: Store, moment: datetime, depot: str | None, category: str | None
) -> list[dict[str, Any]]:
    stamp = format_instant(moment)
    return store.fetch_all(
        _SELECT + " WHERE (? IS NULL OR d.code = ?) AND (? IS NULL OR c.code = ?) ORDER BY a.code",
        (stamp,) * 9 + (depot, depot, category, category),
    )


def ageing_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    stale_days: int = 90,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Idle ageing of the rentable fleet at ``as_of``, stalest first.

    ``depot_code``/``category_code`` narrow the fleet; unknown codes
    are refused rather than answered with an empty report. ``limit``
    caps the asset list after sorting; totals, buckets and rollups
    always cover the whole selected fleet, and every view's counts
    and replacement cents sum back to the totals exactly. Sorting is
    idle seconds descending, then replacement value descending, then
    code, so the most capital-heavy stale asset leads.
    """
    moment = _evaluation_instant(as_of)
    stale = _checked_int(stale_days, field="stale_days", maximum=_MAX_STALE_DAYS)
    capped = None if limit is None else _checked_int(limit, field="limit", maximum=_MAX_LIMIT)
    depot = _registered_filter(store, "depots", depot_code, field="depot_code")
    category = _registered_filter(store, "categories", category_code, field="category_code")
    stale_seconds = stale * _DAY_SECONDS
    entries: list[dict[str, Any]] = []
    excluded_future = 0
    excluded_retired = 0
    excluded_lost = 0
    excluded_replacement = 0
    for row in _fetch(store, moment, depot, category):
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded_future += 1
            continue
        if row["status"] not in _RENTABLE:
            if row["status"] == "retired":
                excluded_retired += 1
            else:
                excluded_lost += 1
            excluded_replacement += int(row["replacement_cents"])
            continue
        entries.append(_entry(row, moment, stale_seconds))
    entries.sort(
        key=lambda entry: (
            -int(entry["idle_seconds"]),
            -int(entry["replacement_cents"]),
            str(entry["asset_code"]),
        )
    )

    totals = _summary(entries)
    totals.update(
        {
            "stale_share_percent": _percent(int(totals["stale_count"]), len(entries)),
            "capital_at_risk_cents": totals["stale_replacement_cents"],
            "capital_at_risk_share_percent": _percent(
                int(totals["stale_replacement_cents"]), int(totals["replacement_cents"])
            ),
            "stalest_asset_code": entries[0]["asset_code"] if entries else None,
            "excluded_not_in_service": excluded_future,
            "excluded_retired_count": excluded_retired,
            "excluded_lost_count": excluded_lost,
            "excluded_replacement_cents": excluded_replacement,
        }
    )

    buckets = []
    for name in _BUCKET_NAMES:
        group = [entry for entry in entries if entry["bucket"] == name]
        buckets.append(
            {
                "bucket": name,
                **_summary(group),
                "share_percent": _percent(len(group), len(entries)),
                "replacement_share_percent": _percent(
                    sum(int(entry["replacement_cents"]) for entry in group),
                    int(totals["replacement_cents"]),
                ),
            }
        )
    by_depot = []
    for depot_row in store.fetch_all("SELECT code, active FROM depots ORDER BY code"):
        if depot is not None and depot_row["code"] != depot:
            continue
        group = [entry for entry in entries if entry["depot_code"] == depot_row["code"]]
        by_depot.append(
            {
                "depot_code": depot_row["code"],
                "active": bool(depot_row["active"]),
                **_summary(group),
            }
        )
    by_category = []
    for category_row in store.fetch_all("SELECT code FROM categories ORDER BY code"):
        if category is not None and category_row["code"] != category:
            continue
        group = [entry for entry in entries if entry["category_code"] == category_row["code"]]
        by_category.append({"category_code": category_row["code"], **_summary(group)})
    by_status = [
        {"status": status, **_summary([e for e in entries if e["status"] == status])}
        for status in _RENTABLE
    ]

    return {
        "as_of": format_instant(moment),
        "stale_days": stale,
        "depot_code": depot,
        "category_code": category,
        "assets": entries if capped is None else entries[:capped],
        "assets_truncated": capped is not None and len(entries) > capped,
        "buckets": buckets,
        "by_depot": by_depot,
        "by_category": by_category,
        "by_status": by_status,
        "totals": totals,
    }


def asset_ageing(
    store: Store,
    asset_code: str,
    *,
    as_of: Instant | None = None,
    stale_days: int = 90,
) -> dict[str, Any]:
    """One asset's ageing entry, with its rank in the rentable fleet.

    Rank 1 is the stalest rentable asset at ``as_of``. A retired or
    lost asset answers with ``ageing_rank`` ``None`` rather than a
    fabricated place in a fleet it has left. Unknown code is
    ``asset_not_found``; not yet in service is ``bad_time``.
    """
    moment = _evaluation_instant(as_of)
    stale = _checked_int(stale_days, field="stale_days", maximum=_MAX_STALE_DAYS)
    code = require_code(asset_code, field="asset_code")
    stamp = format_instant(moment)
    row = store.fetch_one(_SELECT + " WHERE a.code = ?", (stamp,) * 9 + (code,))
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    if parse_instant(str(row["created_at"]), field="created_at") > moment:
        raise ValidationError(
            f"asset {code!r} enters service after {format_instant(moment)}", code="bad_time"
        )
    entry = _entry(row, moment, stale * _DAY_SECONDS)
    rank: int | None = None
    fleet_count = 0
    if row["status"] in _RENTABLE:
        report = ageing_report(store, as_of=moment, stale_days=stale)
        ranked = report["assets"]
        fleet_count = len(ranked)
        rank = next(index + 1 for index, item in enumerate(ranked) if item["asset_code"] == code)
    return {
        **entry,
        "as_of": format_instant(moment),
        "stale_days": stale,
        "ageing_rank": rank,
        "fleet_asset_count": fleet_count,
    }


ageing_rows = _projected_rows_fn(
    "an asset ageing report",
    "asset_code depot_code category_code status bucket idle_days idle_basis "
    "last_return_at hire_count stale action next_bucket_at daily_rate_cents "
    "replacement_cents forgone_list_cents days_since_service days_since_inspection",
    ("asset_code", "idle_seconds"),
)
