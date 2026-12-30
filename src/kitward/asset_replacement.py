"""Asset replacement planning from age, upkeep cost and downtime.

One read-only report answering which assets are wearing out their
welcome: every asset in service at ``as_of`` is scored from three
measured inputs, never from a guess.

- **Age.** Seconds since the asset entered service (its register
  ``created_at``, the same in-service instant depreciation uses)
  against a planning life of ``life_years`` 365-day years. The age
  score is the life fraction consumed, capped at 100 once the asset
  is at or past its planning life.
- **Maintenance cost ratio.** Lifetime cost of ``done`` maintenance
  orders starting at or before ``as_of``, as a percentage of the
  asset's replacement cost. The cost score is that ratio capped at
  100: an asset that has eaten its own replacement price in upkeep
  scores full marks. A zero replacement cost with any upkeep spend
  also scores 100 (the ratio itself is then ``None``, not invented);
  zero cost and zero spend scores 0.
- **Downtime.** Seconds covered by ``done`` or ``in_progress``
  maintenance orders, clipped to the asset's life up to ``as_of``
  and merged so overlapping orders never double-count, as a
  percentage of age. The downtime score reaches 100 at 20 percent
  of life spent in the workshop and scales linearly below that.

The replacement score is the weighted sum -- age 40, maintenance
cost 35, downtime 25 -- so it also runs 0 to 100. An asset is a
replacement candidate when its score reaches ``min_score`` and it is
still in the working fleet (``available`` or ``maintenance``);
retired and lost assets are listed with their scores but never
candidates, because replacing them is a disposal decision, not a
planning one. Bands are fixed regardless of ``min_score``:
``replace_now`` at 80 or more, ``plan`` from 60, ``monitor`` below.

Assets that entered service after ``as_of`` did not exist yet: they
are excluded from every row and total and counted in
``excluded_not_in_service``. Percentages and scores are exact
rationals rounded half-up to two decimals only for presentation;
candidate and band decisions use the exact score, so a displayed
60.0 that is really 59.996 does not sneak over the line.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward.asset_replacement_scoring import asset_entry as _asset_entry
from kitward.asset_report_support import projected_rows_fn as _projected_rows_fn
from kitward.asset_report_support import report_asset_entry_fn as _report_asset_entry_fn
from kitward.asset_report_support import scoped_assets as _scoped_assets
from kitward.markers import stored_moment as _checked_instant
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

Instant = datetime | str

DEFAULT_LIFE_YEARS = 10
DEFAULT_MIN_SCORE = 60
MAX_LIFE_YEARS = 50


def replacement_report(
    store: Store,
    *,
    as_of: Instant | None = None,
    life_years: int = DEFAULT_LIFE_YEARS,
    min_score: int = DEFAULT_MIN_SCORE,
) -> dict[str, Any]:
    """Score every asset for replacement, worst first.

    Rows sort by exact replacement score descending, then asset code,
    so the planning conversation starts at the top. ``candidates``
    repeats the candidate codes in that order and
    ``candidate_budget_cents`` sums their replacement costs: the
    money a replacement round would need at register prices.
    """
    moment = _checked_instant(as_of, field="as_of")
    life_years = require_int(life_years, field="life_years", minimum=1, maximum=MAX_LIFE_YEARS)
    min_score = require_int(min_score, field="min_score", minimum=0, maximum=100)
    rows = _scoped_assets(
        store,
        "a.id, a.code, a.status, a.replacement_cents, "
        "a.created_at, d.code AS depot_code, c.code AS category_code",
    )
    orders_by_asset: dict[int, list[dict[str, Any]]] = {}
    for order in store.fetch_all(
        "SELECT asset_id, starts_at, ends_at, status, cost_cents "
        "FROM maintenance_orders ORDER BY asset_id, starts_at, id"
    ):
        orders_by_asset.setdefault(int(order["asset_id"]), []).append(order)

    scored: list[tuple[dict[str, Any], Fraction]] = []
    excluded = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") > moment:
            excluded += 1
            continue
        scored.append(
            _asset_entry(
                row, orders_by_asset.get(int(row["id"]), []), moment, life_years, min_score
            )
        )
    scored.sort(key=lambda pair: (-pair[1], pair[0]["asset_code"]))
    entries = [entry for entry, _score in scored]
    candidates = [entry for entry in entries if entry["candidate"]]

    def rollup(key: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            groups.setdefault(str(entry[key]), []).append(entry)
        return [
            {
                key: name,
                "asset_count": len(group),
                "candidate_count": sum(1 for entry in group if entry["candidate"]),
                "candidate_budget_cents": sum(
                    int(entry["replacement_cents"]) for entry in group if entry["candidate"]
                ),
            }
            for name, group in sorted(groups.items())
        ]

    return {
        "as_of": format_instant(moment),
        "life_years": life_years,
        "min_score": min_score,
        "assets": entries,
        "candidates": [entry["asset_code"] for entry in candidates],
        "candidate_count": len(candidates),
        "candidate_budget_cents": sum(int(entry["replacement_cents"]) for entry in candidates),
        "by_band": {
            band: sum(1 for entry in entries if entry["band"] == band)
            for band in ("replace_now", "plan", "monitor")
        },
        "by_depot": rollup("depot_code"),
        "by_category": rollup("category_code"),
        "excluded_not_in_service": excluded,
    }


asset_replacement = _report_asset_entry_fn(
    "asset_replacement",
    replacement_report,
    ("as_of", "life_years", "min_score"),
    "One asset's replacement entry; unknown or unborn assets refuse.",
)


replacement_rows = _projected_rows_fn(
    "a replacement report",
    "asset_code depot_code category_code status age_days age_score "
    "maintenance_cost_cents maintenance_cost_ratio_percent downtime_percent "
    "replacement_score band candidate replacement_cents",
)
