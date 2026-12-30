"""Seasonal rate calendar: dated percent adjustments without a table.

The calendar lives with the caller, not in the database: every call
takes a mapping with one ``seasons`` list, for example::

    {
        "seasons": [
            {
                "name": "peak",
                "starts_on": "2026-06-01",
                "ends_on": "2026-09-01",
                "percent": 25,
            },
            {
                "name": "winter",
                "starts_on": "2026-12-01",
                "ends_on": "2027-02-01",
                "percent": -20,
            },
        ]
    }

Each season is a half-open UTC date range ``[starts_on, ends_on)``:
the start date is in season, the end date is not, so a season ending
1 September and another starting 1 September touch without clashing.
Seasons must not overlap — a date carrying two percents would make
the price depend on list order — and names must be unique, because a
preview names the season that priced each day. ``percent`` is a whole
number from -90 to 200, never zero: positive uplifts the standard
daily rate, negative discounts it, and a zero season would be a
calendar entry that claims to adjust prices while changing nothing.

:func:`price_preview` prices a window day by day beside the standard
price and writes nothing. Billable days follow the standard two-hour
grace, and billable day ``i`` is judged by the UTC date its 24-hour
block starts on — the same convention the weekend uplift uses — so a
hire starting 31 May 23:00 UTC bills its first day at May prices even
though most of it runs in June. Rounding is per asset per day: the
seasonal daily rate is the standard rate plus (or minus) the percent
of it, rounded half away from zero, so every day carries a real
daily rate that could be quoted on its own. Deposits are never
adjusted; a deposit is held, not earned. The preview does not assess
availability (that is :mod:`kitward.quotes`); a blocked customer can
be previewed and is flagged, and retired or lost assets are refused,
as everywhere else.

Limits of the no-table design, stated plainly:

- The calendar is whatever the caller passes on each call. Editing
  it changes prices from then on; nothing records which calendar
  priced a past preview, and folding a seasonal price into a
  reservation is the caller's job — bookings snapshot the standard
  rate unless the caller acts on the preview.
- Dates are UTC calendar dates with no depot-local timezone. A depot
  far from UTC sees its season turn over mid-evening or mid-morning
  local time; the caller who wants local dates must shift the range.
- There is no per-category or per-customer scoping: a season moves
  every asset's rate by the same percent. Negotiated rates are
  :mod:`kitward.rate_cards`, and the two never combine here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
from typing import Any

from kitward import ledger, pricing, selection
from kitward.errors import ValidationError
from kitward.seasonal_calendar import Season as _Season
from kitward.seasonal_calendar import checked_date as _checked_date
from kitward.seasonal_calendar import validated as _validated
from kitward.store import Store
from kitward.trend_support import checked_asset_codes as _checked_asset_codes
from kitward.validation import require_code

_MAX_SELECTION = 1000
_MAX_PREVIEW_DAYS = 3660


def validate_seasonal_calendar(calendar: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a caller-supplied calendar and return it normalised.

    Seasons come back sorted by start date with ISO date text and
    their length in days, so the caller can eyeball exactly what will
    be applied. Overlapping seasons, duplicate names, zero or
    out-of-range percents and malformed dates are refused. Nothing is
    stored — the caller keeps the calendar and passes it on every
    call. An empty calendar is valid and prices everything standard.
    """
    seasons = _validated(calendar)
    return {"seasons": [season.as_dict() for season in seasons], "season_count": len(seasons)}


def season_on(calendar: Mapping[str, Any], on_date: date | str) -> dict[str, Any] | None:
    """The season covering one UTC date, or ``None`` at standard prices."""
    day = _checked_date(on_date, field="on_date")
    for season in _validated(calendar):
        if season.covers(day):
            return season.as_dict()
    return None


def _day_seasons(
    seasons: tuple[_Season, ...], starts_at: datetime, days: int
) -> list[tuple[date, _Season | None]]:
    """Each billable day's UTC block-start date and its season, if any."""
    first_block = starts_at.astimezone(timezone.utc)
    judged: list[tuple[date, _Season | None]] = []
    for offset in range(days):
        day = (first_block + timedelta(days=offset)).date()
        judged.append((day, next((season for season in seasons if season.covers(day)), None)))
    return judged


def price_preview(
    store: Store,
    customer_code: str,
    asset_codes: Sequence[str],
    starts_at: datetime,
    ends_at: datetime,
    calendar: Mapping[str, Any],
) -> dict[str, Any]:
    """Price a window at seasonal rates beside the standard price.

    The customer and every named asset must exist, naming one asset
    twice is refused, and retired or lost assets cannot be previewed
    — the same selection rules as drafting a reservation, minus kits.
    Billable days follow the standard two-hour grace, so the standard
    side agrees cent-for-cent with a plain quote of the same window,
    and each billable day is priced by the season covering the UTC
    date its 24-hour block starts on.

    ``day_breakdown`` names every billable day with its season and
    percent (``None`` at standard prices). Each asset line carries
    the standard daily rate, how many days fell in season and at
    standard, the exact standard and seasonal totals, and
    ``difference_cents`` (seasonal minus standard, negative in a
    discount season). Totals carry both rental prices, the
    difference, the unadjusted deposit, and both upfront sums.
    Nothing is written: no reservation, no audit row.
    """
    seasons = _validated(calendar)
    checked_customer = require_code(customer_code, field="customer_code")
    starts_text, ends_text = selection.checked_window(starts_at, ends_at)
    wanted = _checked_asset_codes(asset_codes)

    customer = selection.customer_row(store, checked_customer)
    selected = selection.expand_selection(store, wanted, [])

    standard = pricing.quote_window(
        starts_at,
        ends_at,
        [int(asset["daily_rate_cents"]) for asset in selected],
        [int(asset["deposit_cents"]) for asset in selected],
    )
    days = standard["days"]
    if days > _MAX_PREVIEW_DAYS:
        raise ValidationError(
            f"a preview covers at most {_MAX_PREVIEW_DAYS} billable days, got {days}",
            code="bad_window",
        )
    judged = _day_seasons(seasons, starts_at, days)
    season_days = sum(1 for _day, season in judged if season is not None)

    lines: list[dict[str, Any]] = []
    seasonal_rental = 0
    for asset in selected:
        standard_daily = int(asset["daily_rate_cents"])
        seasonal_cents = sum(
            season.seasonal_daily_rate_cents(standard_daily) if season else standard_daily
            for _day, season in judged
        )
        seasonal_rental += seasonal_cents
        lines.append(
            {
                "asset_code": asset["code"],
                "standard_daily_rate_cents": standard_daily,
                "season_days": season_days,
                "standard_days": days - season_days,
                "standard_cents": days * standard_daily,
                "seasonal_cents": seasonal_cents,
                "difference_cents": seasonal_cents - days * standard_daily,
            }
        )

    standard_rental = ledger.require_storable_cents(
        standard["rental_cents"], field="standard_rental_cents"
    )
    seasonal_rental = ledger.require_storable_cents(seasonal_rental, field="seasonal_rental_cents")
    deposit = standard["deposit_cents"]
    return {
        "customer_code": checked_customer,
        "customer_blocked": bool(customer["blocked"]),
        "starts_at": starts_text,
        "ends_at": ends_text,
        "days": days,
        "season_days": season_days,
        "standard_days": days - season_days,
        "day_breakdown": [
            {
                "date": day.isoformat(),
                "season": season.name if season else None,
                "percent": season.percent if season else None,
            }
            for day, season in judged
        ],
        "lines": lines,
        "standard_rental_cents": standard_rental,
        "seasonal_rental_cents": seasonal_rental,
        "difference_cents": seasonal_rental - standard_rental,
        "deposit_cents": deposit,
        "standard_upfront_cents": standard_rental + deposit,
        "seasonal_upfront_cents": seasonal_rental + deposit,
    }
