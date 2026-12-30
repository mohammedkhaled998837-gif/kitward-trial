"""Fleet age profile: how old the register is, and where the age sits.

Age is measured from each asset's ``created_at`` — the in-service
instant the depreciation model also uses, because the register carries
no purchase date — to ``as_of``. That makes this a profile of the
register as recorded, not of manufacture dates: an asset registered
late reads young. Ages are exact seconds; presentation in days and
365-day years is two decimals, half-up, and never feeds a decision.

Bands split on exact age in 365-day years, lower bound inclusive:
``under_1y``, ``1_to_3y``, ``3_to_5y``, ``5_to_10y``, ``over_10y``.
An asset exactly 365 days old is in ``1_to_3y``, not ``under_1y``.

``life_years`` is the caller's nominal service life. An asset is
``past_life`` once its exact age exceeds that life, and
``remaining_life_percent`` goes negative past it rather than clamping
at zero, so an overdue fleet cannot read as merely finished. The
value-weighted mean age weights each asset by replacement cost, so a
young cheap tail cannot hide an old expensive core; it is ``None``
when the fleet carries no replacement value to weight by.

Assets registered after ``as_of`` did not exist yet: excluded from
every figure and counted in ``excluded_not_in_service``. Retired and
lost assets stay in, grouped under their status, because dropping
them would hide the oldest part of the register. Depot and category
are current register values. Read-only.
"""

from __future__ import annotations

from typing import Any

from kitward.asset_age_profile_support import BANDS as _BANDS
from kitward.asset_age_profile_support import DAY_SECONDS as _DAY_SECONDS
from kitward.asset_age_profile_support import MAX_LIFE_YEARS as _MAX_LIFE_YEARS
from kitward.asset_age_profile_support import MAX_LIMIT as _MAX_LIMIT
from kitward.asset_age_profile_support import STATUSES as _STATUSES
from kitward.asset_age_profile_support import WORKING as _WORKING
from kitward.asset_age_profile_support import YEAR_SECONDS as _YEAR_SECONDS
from kitward.asset_age_profile_support import Instant
from kitward.asset_age_profile_support import entry as _entry
from kitward.asset_age_profile_support import evaluation_instant as _evaluation_instant
from kitward.asset_age_profile_support import percent as _percent
from kitward.asset_age_profile_support import summary as _summary
from kitward.asset_report_support import checked_int as _checked_int
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import registered_filter as _registered_filter
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code

__all__ = ["Instant", "age_profile", "age_rows", "asset_age"]


def age_profile(
    store: Store,
    *,
    as_of: Instant | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    life_years: int = 10,
    limit: int | None = None,
) -> dict[str, Any]:
    """Age profile of the fleet at ``as_of``, oldest asset first.

    ``depot_code``/``category_code`` narrow the fleet; unknown codes
    are refused rather than answered with an empty profile, so a
    mistyped filter cannot read as a young fleet. ``limit`` caps the
    asset list after sorting; totals, bands and rollups always cover
    the whole selected fleet. Band, depot, category and status views
    are zero-filled, and every view's counts and replacement cents
    sum back to the totals exactly.
    """
    moment = _evaluation_instant(as_of)
    life = _checked_int(life_years, field="life_years", maximum=_MAX_LIFE_YEARS)
    capped = None if limit is None else _checked_int(limit, field="limit", maximum=_MAX_LIMIT)
    depot = _registered_filter(store, "depots", depot_code, field="depot_code")
    category = _registered_filter(store, "categories", category_code, field="category_code")
    rows = _scoped_assets(
        store,
        "a.code, a.name, a.status, a.replacement_cents, "
        "a.meter_hours, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot,
        category,
    )
    life_seconds = life * _YEAR_SECONDS
    entries: list[dict[str, Any]] = []
    excluded = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded += 1
            continue
        entries.append(_entry(row, moment, life_seconds))
    entries.sort(key=lambda entry: (-int(entry["age_seconds"]), str(entry["asset_code"])))

    totals = _summary(entries)
    total_count = int(totals["asset_count"])
    total_replacement = int(totals["replacement_cents"])
    totals.update(
        {
            "working_count": sum(1 for entry in entries if entry["status"] in _WORKING),
            "retired_count": sum(1 for entry in entries if entry["status"] == "retired"),
            "lost_count": sum(1 for entry in entries if entry["status"] == "lost"),
            "excluded_not_in_service": excluded,
            "past_life_share_percent": _percent(int(totals["past_life_count"]), total_count),
            "past_life_replacement_share_percent": _percent(
                int(totals["past_life_replacement_cents"]), total_replacement
            ),
            "oldest_asset_code": entries[0]["asset_code"] if entries else None,
            "newest_asset_code": entries[-1]["asset_code"] if entries else None,
        }
    )

    bands = []
    for name, lower in _BANDS:
        group = [entry for entry in entries if entry["band"] == name]
        bands.append(
            {
                "band": name,
                "from_age_days": lower // _DAY_SECONDS,
                **_summary(group),
                "share_percent": _percent(len(group), total_count),
                "replacement_share_percent": _percent(
                    sum(int(entry["replacement_cents"]) for entry in group), total_replacement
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
        for status in _STATUSES
    ]
    cohorts = []
    for year in sorted({int(entry["in_service_year"]) for entry in entries}):
        group = [entry for entry in entries if entry["in_service_year"] == year]
        cohorts.append({"in_service_year": year, **_summary(group)})

    return {
        "as_of": format_instant(moment),
        "life_years": life,
        "depot_code": depot,
        "category_code": category,
        "assets": entries if capped is None else entries[:capped],
        "assets_truncated": capped is not None and total_count > capped,
        "bands": bands,
        "by_depot": by_depot,
        "by_category": by_category,
        "by_status": by_status,
        "cohorts": cohorts,
        "totals": totals,
    }


def asset_age(
    store: Store,
    asset_code: str,
    *,
    as_of: Instant | None = None,
    life_years: int = 10,
) -> dict[str, Any]:
    """One asset's age entry, with its rank in the fleet by age.

    Rank 1 is the oldest asset in service at ``as_of``; ties break by
    code, matching the profile order. An unknown code is
    ``asset_not_found`` and an asset not yet in service is
    ``bad_time``, never a negative age.
    """
    moment = _evaluation_instant(as_of)
    life = _checked_int(life_years, field="life_years", maximum=_MAX_LIFE_YEARS)
    code = require_code(asset_code, field="asset_code")
    row = store.fetch_one(
        "SELECT a.code, a.name, a.status, a.replacement_cents, a.meter_hours, "
        "a.created_at, d.code AS depot_code, c.code AS category_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id WHERE a.code = ?",
        (code,),
    )
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    if parse_instant(str(row["created_at"]), field="created_at") > moment:
        raise ValidationError(
            f"asset {code!r} enters service after {format_instant(moment)}", code="bad_time"
        )
    profile = age_profile(store, as_of=moment, life_years=life)
    ranked = profile["assets"]
    rank = next(index + 1 for index, entry in enumerate(ranked) if entry["asset_code"] == code)
    entry = ranked[rank - 1]
    return {
        **entry,
        "as_of": profile["as_of"],
        "life_years": life,
        "age_rank": rank,
        "fleet_asset_count": len(ranked),
    }


age_rows = _projected_rows_fn(
    "an age profile",
    "asset_code depot_code category_code status in_service_at age_days age_years "
    "band replacement_cents meter_hours past_life remaining_life_percent",
    ("asset_code", "age_seconds"),
)
