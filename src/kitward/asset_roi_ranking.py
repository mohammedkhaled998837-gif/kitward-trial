"""Fleet-wide asset ROI ranking with exact payback.

One read-only report ranking every asset by how much of its
replacement cost its lifetime net contribution has earned back, so
the buying conversation starts with the assets that already paid for
themselves and ends with the ones still underwater.

Conventions match the per-asset figure in
:func:`kitward.asset_reports.asset_roi`, so a ranking row and the
single-asset answer never disagree on the same money:

- Revenue is ``rental``, ``late`` and ``damage`` charges recorded at
  or before ``as_of``; cleaning, delivery and other charges are
  operating pass-throughs and stay out. A charge on a multi-asset
  rental splits evenly across the reservation lines, remainder cents
  (sign-carrying, so credits split exactly) to the first line by
  asset code.
- Maintenance cost is ``done`` orders starting at or before
  ``as_of``. Net contribution is revenue less maintenance, in exact
  integer cents.
- ``payback_percent`` is net as a percentage of replacement cost.
  A zero replacement cost has no percent to rank on: the asset is
  banded ``no_cost_basis``, reports ``None`` percents rather than an
  invented infinity, and sorts after every ranked asset.
- ``first_paid_back_at`` is the first instant the running net --
  charge shares at their recording instant, maintenance at its
  start -- reached the replacement cost, grouping same-instant
  events before judging. It is a historical crossing: later upkeep
  can pull the current net back under the line, and ``paid_back``
  (current net at or over replacement) says so separately.
- Annualised figures spread the net over the asset's age in
  365-day years. ``projected_payback_days`` extends that exact
  daily rate to the remaining cents; it is ``None`` when the rate
  is not positive, never a fabricated date. An asset already paid
  back projects zero days and no instant, because the crossing is
  in ``first_paid_back_at``, not the future.

Ranking is by exact payback fraction descending, then net cents
descending, then asset code, with sequential ranks. Bands and rank
use the exact fraction; percents are rounded half-up to two
decimals only for presentation. Assets entering service after
``as_of`` are excluded from rows and totals and counted in
``excluded_not_in_service``. Depot and category are current
register values, so moving an asset restates its group.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import report_asset_entry_fn as _report_asset_entry_fn
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.asset_roi_ranking_scoring import BANDS, MAX_LIMIT, Instant
from kitward.asset_roi_ranking_scoring import checked_instant as _checked_instant
from kitward.asset_roi_ranking_scoring import entry as _entry
from kitward.asset_roi_ranking_scoring import two_decimals as _two_decimals
from kitward.errors import NotFoundError
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_code, require_int

__all__ = [
    "BANDS",
    "MAX_LIMIT",
    "Instant",
    "ranked_asset_roi",
    "roi_ranking",
    "roi_rows",
]


def _charge_events(store: Store, moment_text: str) -> dict[int, list[tuple[datetime, int, str]]]:
    """Per-asset revenue shares: (instant, cents, kind), set-based."""
    rows = store.fetch_all(
        """
        WITH line_positions AS (
            SELECT rl.reservation_id AS reservation_id,
                   rl.asset_id AS asset_id,
                   COUNT(*) OVER (PARTITION BY rl.reservation_id) AS line_count,
                   ROW_NUMBER() OVER (
                       PARTITION BY rl.reservation_id ORDER BY a.code
                   ) AS position
            FROM reservation_lines rl
            JOIN assets a ON a.id = rl.asset_id
        )
        SELECT lp.asset_id AS asset_id, c.kind AS kind,
               c.created_at AS created_at,
               c.amount_cents / lp.line_count
                   + CASE WHEN lp.position = 1
                          THEN c.amount_cents
                               - (c.amount_cents / lp.line_count) * lp.line_count
                          ELSE 0 END AS share_cents
        FROM charges c
        JOIN rentals rt ON rt.id = c.rental_id
        JOIN line_positions lp ON lp.reservation_id = rt.reservation_id
        WHERE c.kind IN ('rental', 'late', 'damage') AND c.created_at <= ?
        ORDER BY lp.asset_id, c.created_at, c.id
        """,
        (moment_text,),
    )
    events: dict[int, list[tuple[datetime, int, str]]] = {}
    for row in rows:
        events.setdefault(int(row["asset_id"]), []).append(
            (
                parse_instant(str(row["created_at"]), field="created_at"),
                int(row["share_cents"]),
                str(row["kind"]),
            )
        )
    return events


def roi_ranking(
    store: Store,
    *,
    as_of: Instant | None = None,
    depot_code: str | None = None,
    category_code: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Rank the fleet by exact payback, best first. Read-only.

    ``limit`` caps the returned rows after ranking; totals and
    rollups always cover every asset the filters select. Unknown
    depot or category filters refuse rather than reading as an
    empty fleet.
    """
    moment = _checked_instant(as_of, field="as_of")
    moment_text = format_instant(moment)
    if limit is not None:
        limit = require_int(limit, field="limit", minimum=1, maximum=MAX_LIMIT)
    depot_filter: str | None = None
    if depot_code is not None:
        depot_filter = require_code(depot_code, field="depot_code")
        if store.fetch_one("SELECT id FROM depots WHERE code = ?", (depot_filter,)) is None:
            raise NotFoundError(f"no depot with code {depot_filter!r}", code="depot_not_found")
    category_filter: str | None = None
    if category_code is not None:
        category_filter = require_code(category_code, field="category_code")
        if store.fetch_one("SELECT id FROM categories WHERE code = ?", (category_filter,)) is None:
            raise NotFoundError(
                f"no category with code {category_filter!r}", code="category_not_found"
            )

    rows = _scoped_assets(
        store,
        "a.id, a.code, a.name, a.status, "
        "a.replacement_cents, a.created_at, d.code AS depot_code, "
        "c.code AS category_code",
        depot_filter,
        category_filter,
    )
    charges_by_asset = _charge_events(store, moment_text)
    maintenance_by_asset: dict[int, list[tuple[datetime, int]]] = {}
    for order in store.fetch_all(
        "SELECT asset_id, starts_at, cost_cents FROM maintenance_orders "
        "WHERE status = 'done' AND starts_at <= ? ORDER BY asset_id, starts_at, id",
        (moment_text,),
    ):
        maintenance_by_asset.setdefault(int(order["asset_id"]), []).append(
            (parse_instant(str(order["starts_at"]), field="starts_at"), int(order["cost_cents"]))
        )
    rentals_by_asset: dict[int, tuple[int, int]] = {}
    for rental in store.fetch_all(
        """
        SELECT rl.asset_id AS asset_id,
               COUNT(DISTINCT rt.id) AS rental_count,
               COALESCE(SUM(CAST(strftime('%s', MIN(COALESCE(rt.returned_at, ?), ?))
                                 - strftime('%s', rt.checked_out_at) AS INTEGER)), 0)
                   AS rented_seconds
        FROM reservation_lines rl
        JOIN rentals rt ON rt.reservation_id = rl.reservation_id
        WHERE rt.checked_out_at <= ?
        GROUP BY rl.asset_id
        """,
        (moment_text, moment_text, moment_text),
    ):
        rentals_by_asset[int(rental["asset_id"])] = (
            int(rental["rental_count"]),
            max(int(rental["rented_seconds"]), 0),
        )

    scored: list[tuple[dict[str, Any], Fraction | None]] = []
    excluded = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded += 1
            continue
        asset_id = int(row["id"])
        rental_count, rented_seconds = rentals_by_asset.get(asset_id, (0, 0))
        scored.append(
            _entry(
                row,
                charges_by_asset.get(asset_id, []),
                maintenance_by_asset.get(asset_id, []),
                rental_count,
                rented_seconds,
                moment,
            )
        )

    def sort_key(pair: tuple[dict[str, Any], Fraction | None]) -> tuple[Any, ...]:
        entry, payback = pair
        if payback is None:
            return (1, Fraction(0), -int(entry["net_cents"]), entry["asset_code"])
        return (0, -payback, -int(entry["net_cents"]), entry["asset_code"])

    scored.sort(key=sort_key)
    entries = []
    for rank, (entry, _payback) in enumerate(scored, start=1):
        entries.append({"rank": rank, **entry})

    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            groups.setdefault(str(entry[key]), []).append(entry)
        result = []
        for name, group in sorted(groups.items()):
            replacement = sum(int(entry["replacement_cents"]) for entry in group)
            net = sum(int(entry["net_cents"]) for entry in group)
            result.append(
                {
                    key: name,
                    "asset_count": len(group),
                    "replacement_cents": replacement,
                    "net_cents": net,
                    "payback_percent": (
                        _two_decimals(Fraction(net * 100, replacement)) if replacement > 0 else None
                    ),
                    "paid_back_count": sum(1 for entry in group if entry["paid_back"]),
                }
            )
        return result

    total_replacement = sum(int(entry["replacement_cents"]) for entry in entries)
    total_net = sum(int(entry["net_cents"]) for entry in entries)
    return {
        "as_of": moment_text,
        "depot_code": depot_filter,
        "category_code": category_filter,
        "assets": entries[:limit] if limit is not None else entries,
        "asset_count": len(entries),
        "truncated": limit is not None and len(entries) > limit,
        "by_band": {band: sum(1 for entry in entries if entry["band"] == band) for band in BANDS},
        "by_depot": rollup("depot_code"),
        "by_category": rollup("category_code"),
        "totals": {
            "replacement_cents": total_replacement,
            "revenue_cents": sum(int(entry["revenue_cents"]) for entry in entries),
            "maintenance_cost_cents": sum(
                int(entry["maintenance_cost_cents"]) for entry in entries
            ),
            "net_cents": total_net,
            "payback_percent": (
                _two_decimals(Fraction(total_net * 100, total_replacement))
                if total_replacement > 0
                else None
            ),
            "remaining_to_payback_cents": sum(
                int(entry["remaining_to_payback_cents"]) for entry in entries
            ),
            "paid_back_count": sum(1 for entry in entries if entry["paid_back"]),
        },
        "excluded_not_in_service": excluded,
    }


ranked_asset_roi = _report_asset_entry_fn(
    "ranked_asset_roi",
    roi_ranking,
    ("as_of",),
    "One asset's ranking entry, keeping its fleet-wide rank.",
)


roi_rows = _projected_rows_fn(
    "an ROI ranking report",
    "rank asset_code depot_code category_code status replacement_cents "
    "revenue_cents maintenance_cost_cents net_cents payback_percent band "
    "remaining_to_payback_cents annualised_roi_percent projected_payback_days",
)
