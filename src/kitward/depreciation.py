"""Asset depreciation schedules and fleet valuation.

Read-only reporting over the asset register; no schema of its own. The
register carries no purchase price, so the cost basis is the asset's
``replacement_cents`` and the in-service instant is its ``created_at``.
That makes these figures a valuation model over the register as it
stands, not an accounting ledger: revaluing an asset (editing its
replacement cost) restates its whole schedule.

Conventions, chosen once and applied everywhere:

- Money is integer cents. Salvage value is ``salvage_percent`` of cost,
  rounded half away from zero (see :func:`kitward.money.percent_of`);
  the depreciable base is cost minus salvage and is depreciated to
  exactly zero over the life, never below salvage.
- The life is split into monthly periods anchored on the in-service
  instant: period *i* runs from ``in_service + i months`` to
  ``in_service + (i + 1) months`` in calendar months, clamping the day
  to the target month's length (31 January + 1 month is 28 February,
  + 2 months is 31 March again).
- Only completed periods count. ``as_of`` mid-period accumulates the
  periods that have ended by then; there is no daily proration.
- Straight line spreads the base evenly using cumulative rounding:
  accumulated after period *i* is the base times *i* over the period
  count, rounded half up, so period amounts differ by at most one cent
  and the schedule sums to the base exactly.
- Declining balance is double-declining on the opening book value
  (monthly rate ``2 / period count``), switching to straight line over
  the remaining periods once that yields more, and capped so the book
  value never falls below salvage. The switch is what lets the final
  period land on salvage instead of leaving a tail or spiking.
"""

from __future__ import annotations

import calendar
from datetime import datetime
from typing import Any

from kitward import markers
from kitward.asset_report_support import asset_row
from kitward.errors import ValidationError
from kitward.money import percent_of
from kitward.store import Store
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_choice, require_int

METHODS = ("straight_line", "declining_balance")
ASSET_STATUSES = ("available", "maintenance", "retired", "lost")
MAX_LIFE_YEARS = 50
MAX_SALVAGE_PERCENT = 90


def _checked_terms(method: str, life_years: int, salvage_percent: int) -> tuple[str, int, int]:
    """Validate the three schedule terms every entry point shares."""
    return (
        require_choice(method, METHODS, field="method"),
        require_int(life_years, field="life_years", minimum=1, maximum=MAX_LIFE_YEARS),
        require_int(
            salvage_percent, field="salvage_percent", minimum=0, maximum=MAX_SALVAGE_PERCENT
        ),
    )


def _checked_as_of(as_of: datetime | None) -> datetime:
    """Normalise ``as_of`` to UTC at second precision; naive is refused.

    Text is not accepted here, so the shape is judged locally; the
    shared helper then refuses offset-less/broken tzinfo and fractional
    seconds typed, instead of crashing raw or truncating silently.
    """
    if as_of is not None and (not isinstance(as_of, datetime) or as_of.tzinfo is None):
        raise ValidationError(
            "as_of must be an aware datetime, for example 2026-04-01T00:00:00Z",
            code="bad_time",
        )
    return markers.stored_moment(as_of, field="as_of")


def _add_months(moment: datetime, months: int) -> datetime:
    """``moment`` shifted by calendar months, day clamped to month length."""
    total = moment.year * 12 + (moment.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(moment.day, calendar.monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def _round_half_up(numerator: int, denominator: int) -> int:
    """Round a non-negative rational to the nearest integer, halves up."""
    return (2 * numerator + denominator) // (2 * denominator)


def _period_amounts(cost_cents: int, base_cents: int, periods: int, method: str) -> list[int]:
    """Depreciation amount for each monthly period, summing to the base."""
    if method == "straight_line":
        amounts = []
        accumulated = 0
        for index in range(1, periods + 1):
            target = _round_half_up(base_cents * index, periods)
            amounts.append(target - accumulated)
            accumulated = target
        return amounts
    amounts = []
    book_cents = cost_cents
    remaining_base = base_cents
    for index in range(periods):
        declining = _round_half_up(book_cents * 2, periods)
        straight = _round_half_up(remaining_base, periods - index)
        amount = min(remaining_base, max(declining, straight))
        amounts.append(amount)
        book_cents -= amount
        remaining_base -= amount
    return amounts


def _asset_row(store: Store, asset_code: str) -> dict[str, Any]:
    return asset_row(
        store,
        asset_code,
        "SELECT a.code, a.status, a.replacement_cents, a.created_at, d.code AS depot_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id WHERE a.code = ?",
    )


def _valuation(
    cost_cents: int,
    in_service: datetime,
    method: str,
    life_years: int,
    salvage_percent: int,
    as_of: datetime,
) -> dict[str, Any]:
    """Schedule arithmetic for one asset; the caller handles existence."""
    periods_total = life_years * 12
    salvage_cents = percent_of(cost_cents, salvage_percent)
    base_cents = cost_cents - salvage_cents
    amounts = _period_amounts(cost_cents, base_cents, periods_total, method)
    periods = []
    accumulated = 0
    periods_elapsed = 0
    for index, amount in enumerate(amounts):
        starts_at = _add_months(in_service, index)
        ends_at = _add_months(in_service, index + 1)
        accumulated += amount
        elapsed = ends_at <= as_of
        if elapsed:
            periods_elapsed += 1
        periods.append(
            {
                "period": index + 1,
                "starts_at": format_instant(starts_at),
                "ends_at": format_instant(ends_at),
                "amount_cents": amount,
                "accumulated_cents": accumulated,
                "book_value_cents": cost_cents - accumulated,
                "elapsed": elapsed,
            }
        )
    accumulated_to_date = sum(amounts[:periods_elapsed])
    return {
        "cost_cents": cost_cents,
        "salvage_cents": salvage_cents,
        "depreciable_base_cents": base_cents,
        "periods_total": periods_total,
        "periods_elapsed": periods_elapsed,
        "accumulated_cents": accumulated_to_date,
        "book_value_cents": cost_cents - accumulated_to_date,
        "fully_depreciated": accumulated_to_date >= base_cents,
        "periods": periods,
    }


def schedule(
    store: Store,
    asset_code: str,
    method: str,
    life_years: int,
    salvage_percent: int,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Full monthly depreciation schedule for one asset.

    Every period of the life is listed with its amount, running
    accumulated depreciation and closing book value; ``elapsed`` marks
    the periods completed by ``as_of`` (default now), and the headline
    accumulated/book figures count only those. ``as_of`` before the
    asset entered service is refused: there is nothing to depreciate
    yet, and a silent zero would look like a valuation.
    """
    method, life_years, salvage_percent = _checked_terms(method, life_years, salvage_percent)
    moment = _checked_as_of(as_of)
    row = _asset_row(store, asset_code)
    in_service = parse_instant(str(row["created_at"]), field="created_at")
    if moment < in_service:
        raise ValidationError(
            f"as_of {format_instant(moment)} is before asset {row['code']!r} "
            f"entered service at {format_instant(in_service)}",
            code="bad_time",
        )
    result = _valuation(
        int(row["replacement_cents"]), in_service, method, life_years, salvage_percent, moment
    )
    return {
        "asset_code": row["code"],
        "depot_code": row["depot_code"],
        "status": row["status"],
        "method": method,
        "life_years": life_years,
        "salvage_percent": salvage_percent,
        "in_service_at": format_instant(in_service),
        "as_of": format_instant(moment),
        **result,
    }


def book_value(
    store: Store,
    asset_code: str,
    method: str,
    life_years: int,
    salvage_percent: int,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Book value of one asset as of an instant, without the schedule.

    Same terms and refusals as :func:`schedule`; the answer is the
    headline figures only, for callers that do not need every period.
    """
    full = schedule(store, asset_code, method, life_years, salvage_percent, as_of=as_of)
    return {key: value for key, value in full.items() if key != "periods"}


def fleet_valuation(
    store: Store,
    method: str,
    life_years: int,
    salvage_percent: int,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Book value of the whole fleet as of an instant, under one policy.

    Every asset is valued on the same method/life/salvage terms.
    Assets that entered service after ``as_of`` did not exist yet, so
    they are excluded from every total and counted separately in
    ``excluded_not_in_service`` rather than valued at cost. Retired
    and lost assets stay in, grouped under their status, because
    dropping them silently would hide write-offs. ``by_status`` is
    zero-filled for every status and ``by_depot`` lists every depot,
    so a quiet depot reads as zero instead of vanishing.
    """
    method, life_years, salvage_percent = _checked_terms(method, life_years, salvage_percent)
    moment = _checked_as_of(as_of)
    rows = store.fetch_all(
        "SELECT a.code, a.status, a.replacement_cents, a.created_at, d.code AS depot_code "
        "FROM assets a JOIN depots d ON d.id = a.depot_id ORDER BY a.code"
    )
    assets: list[dict[str, Any]] = []
    excluded = 0
    for row in rows:
        in_service = parse_instant(str(row["created_at"]), field="created_at")
        if in_service > moment:
            excluded += 1
            continue
        valued = _valuation(
            int(row["replacement_cents"]), in_service, method, life_years, salvage_percent, moment
        )
        assets.append(
            {
                "asset_code": row["code"],
                "depot_code": row["depot_code"],
                "status": row["status"],
                "in_service_at": format_instant(in_service),
                "cost_cents": valued["cost_cents"],
                "salvage_cents": valued["salvage_cents"],
                "accumulated_cents": valued["accumulated_cents"],
                "book_value_cents": valued["book_value_cents"],
                "fully_depreciated": valued["fully_depreciated"],
            }
        )

    def totals(group: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "asset_count": len(group),
            "cost_cents": sum(int(asset["cost_cents"]) for asset in group),
            "accumulated_cents": sum(int(asset["accumulated_cents"]) for asset in group),
            "book_value_cents": sum(int(asset["book_value_cents"]) for asset in group),
        }

    by_depot = []
    for depot in store.fetch_all("SELECT code FROM depots ORDER BY code"):
        group = [asset for asset in assets if asset["depot_code"] == depot["code"]]
        by_depot.append({"depot_code": depot["code"], **totals(group)})
    by_status = []
    for status in ASSET_STATUSES:
        group = [asset for asset in assets if asset["status"] == status]
        by_status.append({"status": status, **totals(group)})

    return {
        "method": method,
        "life_years": life_years,
        "salvage_percent": salvage_percent,
        "as_of": format_instant(moment),
        "assets": assets,
        "by_depot": by_depot,
        "by_status": by_status,
        "totals": {
            **totals(assets),
            "salvage_cents": sum(int(asset["salvage_cents"]) for asset in assets),
            "fully_depreciated_count": sum(1 for asset in assets if asset["fully_depreciated"]),
            "excluded_not_in_service": excluded,
        },
    }
