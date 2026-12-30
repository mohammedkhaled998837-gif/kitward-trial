"""Fleet availability: what can go out now, and over the next days.

Capacity planning looks weeks ahead; this is the counter question.
At ``as_of`` every rentable asset sits in exactly one state, worst
first: out on hire, in maintenance, in transit, transfer planned,
reserved (confirmed booking covering ``as_of``, not checked out) or
available. Status ``maintenance`` with no open order covering
``as_of`` means an unknown return: it blocks the whole horizon.

Over ``[as_of, as_of + horizon_days)`` availability is exact
asset-seconds from merged blocks: unreturned rentals, confirmed
reservations, open maintenance, planned/in-transit transfers.
An unreturned rental blocks
to the horizon end; its due instant is the expected return beside
the figures, not a promise, and overdue blocks are flagged. The
daily view splits at UTC midnights, so edge days are partial.
Retired/lost are excluded and counted beside the fleet. Read-only.

Block loading, entry shaping and the summary/daily rollups live in
``fleet_availability_blocks``; this module validates, filters and
assembles the report and the single-asset view.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.errors import NotFoundError, ValidationError
from kitward.fleet_availability_blocks import (
    DAY_SECONDS,
    MAX_HORIZON_DAYS,
    MAX_LIMIT,
    RENTABLE,
    ROW_DROP,
    Instant,
    blocks,
    checked_int,
    daily,
    entry,
    evaluation_instant,
    horizon_end,
    require_registered,
    summary,
)
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = ["Instant", "asset_availability", "availability_rows", "fleet_availability_report"]

_SELECT = """
SELECT a.id, a.code, a.name, a.status, a.daily_rate_cents,
       a.replacement_cents, a.created_at,
       d.code AS depot_code, c.code AS category_code
  FROM assets a
  JOIN depots d ON d.id = a.depot_id
  JOIN categories c ON c.id = a.category_id
"""


def _filter(store: Store, table: str, code: str | None, field: str) -> str | None:
    return None if code is None else require_registered(store, table, code, field=field)


def _rollup(
    store: Store,
    entries: list[dict[str, Any]],
    horizon_seconds: int,
    *,
    table: str,
    key: str,
    only: str | None,
) -> list[dict[str, Any]]:
    rows = []
    columns = "code, active" if table == "depots" else "code"
    for row in store.fetch_all(f"SELECT {columns} FROM {table} ORDER BY code"):  # noqa: S608
        if only is not None and row["code"] != only:
            continue
        group = [item for item in entries if item[key] == row["code"]]
        extra = {"active": bool(row["active"])} if table == "depots" else {}
        rows.append({key: row["code"], **extra, **summary(group, horizon_seconds)})
    return rows


def fleet_availability_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    horizon_days: int = 14,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Fleet availability at ``as_of`` and over the horizon after it.

    Available-now assets lead, then horizon availability, then code.
    ``limit`` caps the list; totals/daily/rollups cover the fleet.
    """
    moment = evaluation_instant(as_of)
    horizon = checked_int(horizon_days, field="horizon_days", maximum=MAX_HORIZON_DAYS)
    capped = None if limit is None else checked_int(limit, field="limit", maximum=MAX_LIMIT)
    depot = _filter(store, "depots", depot_code, "depot_code")
    category = _filter(store, "categories", category_code, "category_code")
    end = horizon_end(moment, horizon)
    horizon_seconds = horizon * DAY_SECONDS
    loaded = blocks(store, moment, end)
    entries: list[dict[str, Any]] = []
    excluded_future = excluded_retired = excluded_lost = 0
    excluded_replacement = 0
    for row in store.fetch_all(
        _SELECT + " WHERE (? IS NULL OR d.code = ?) AND (? IS NULL OR c.code = ?) ORDER BY a.code",
        (depot, depot, category, category),
    ):
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded_future += 1
            continue
        if row["status"] not in RENTABLE:
            if row["status"] == "retired":
                excluded_retired += 1
            else:
                excluded_lost += 1
            excluded_replacement += int(row["replacement_cents"])
            continue
        entries.append(entry(row, loaded.get(int(row["id"]), []), moment, end))
    entries.sort(
        key=lambda item: (
            not item["available_now"],
            -int(item["available_seconds"]),
            str(item["asset_code"]),
        )
    )
    for rank, item in enumerate(entries, start=1):
        item["availability_rank"] = rank
    days = daily(entries, moment, end)
    tightest = min(
        days,
        key=lambda day: (
            day["availability_percent"] if day["availability_percent"] is not None else 101.0,
            day["date"],
        ),
        default=None,
    )
    totals = summary(entries, horizon_seconds)
    totals.update(
        {
            "tightest_date": None if tightest is None else tightest["date"],
            "tightest_availability_percent": (
                None if tightest is None else tightest["availability_percent"]
            ),
            "excluded_not_in_service": excluded_future,
            "excluded_retired_count": excluded_retired,
            "excluded_lost_count": excluded_lost,
            "excluded_replacement_cents": excluded_replacement,
        }
    )
    by_depot = _rollup(
        store, entries, horizon_seconds, table="depots", key="depot_code", only=depot
    )
    by_category = _rollup(
        store, entries, horizon_seconds, table="categories", key="category_code", only=category
    )
    public = [{key: value for key, value in item.items() if key != "_merged"} for item in entries]
    return {
        "as_of": format_instant(moment),
        "horizon_days": horizon,
        "horizon_ends_at": format_instant(end),
        "depot_code": depot,
        "category_code": category,
        "assets": public if capped is None else public[:capped],
        "assets_truncated": capped is not None and len(public) > capped,
        "daily": days,
        "by_depot": by_depot,
        "by_category": by_category,
        "totals": totals,
    }


def asset_availability(
    store: Store,
    asset_code: str,
    *,
    as_of: Instant | None = None,
    horizon_days: int = 14,
) -> dict[str, Any]:
    """One asset's availability and fleet rank (1 = most available).

    Retired/lost answers rank ``None``; unknown is
    ``asset_not_found``; not yet in service is ``bad_time``.
    """
    moment = evaluation_instant(as_of)
    horizon = checked_int(horizon_days, field="horizon_days", maximum=MAX_HORIZON_DAYS)
    code = require_code(asset_code, field="asset_code")
    row = store.fetch_one(_SELECT + " WHERE a.code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    if parse_instant(str(row["created_at"]), field="created_at") > moment:
        raise ValidationError(
            f"asset {code!r} enters service after {format_instant(moment)}", code="bad_time"
        )
    end = horizon_end(moment, horizon)
    loaded = blocks(store, moment, end)
    shaped = entry(row, loaded.get(int(row["id"]), []), moment, end)
    shaped.pop("_merged")
    rank: int | None = None
    fleet_count = 0
    available_now_count = 0
    if row["status"] in RENTABLE:
        report = fleet_availability_report(store, as_of=moment, horizon_days=horizon)
        ranked = report["assets"]
        fleet_count = len(ranked)
        available_now_count = int(report["totals"]["available_now_count"])
        rank = next(index + 1 for index, item in enumerate(ranked) if item["asset_code"] == code)
    return {
        **shaped,
        "as_of": format_instant(moment),
        "horizon_days": horizon,
        "horizon_ends_at": format_instant(end),
        "availability_rank": rank,
        "fleet_asset_count": fleet_count,
        "fleet_available_now_count": available_now_count,
    }


def availability_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a report to one row per asset; foreign mappings refused."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or any(
        not isinstance(item, Mapping) or "asset_code" not in item or "state" not in item
        for item in assets
    ):
        raise ValidationError("report is not a fleet availability report", code="bad_report")
    return [{key: value for key, value in item.items() if key not in ROW_DROP} for item in assets]
