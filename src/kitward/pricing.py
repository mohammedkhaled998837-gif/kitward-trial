"""Rental pricing: whole billable days, deposits and late charges.

Every amount is integer cents. A rental window bills whole days with a
two-hour grace on the final day, so a 26-hour hire is one day and a hire
one second past 26 hours is two. Deposits are quoted alongside the rental
but never folded into it: a deposit is held, not earned. A late day costs
exactly one day at the asset's daily rate, with no multiplier, so the
charge a customer faces for returning late is the price they already saw
for each day they booked.

A caller may opt in to a :class:`PricingRule` for one quote: a weekend
uplift, a long-rental discount and a customer discount. Without a rule a
quote is exactly the plain day count times the daily rates, as it has
always been; with one, the quote carries a breakdown of how the rental
total was reached. Rules are per quote, never stored pricing policy, and
they never touch the deposit.

An asset may instead carry stored :class:`RateBands`: an hourly rate, a
half-day rate and a minimum billable hours, any of them unset. A banded
asset prices a part-day remainder at the cheapest band that covers it,
never above its daily rate; whole days and the two-hour grace behave
exactly as daily billing. An asset with no bands prices exactly as it
always has. Bands and a pricing rule do not combine in one quote: that
combination is refused rather than guessed. Late days and extensions
still bill whole days at the daily rate, banded or not.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from kitward.errors import ValidationError
from kitward.money import percent_of, require_cents
from kitward.timeparse import billable_days
from kitward.validation import require_int

GRACE = timedelta(hours=2)


def _checked_int(value: int, *, field: str, minimum: int, maximum: int | None = None) -> int:
    """``require_int`` without rendering the offending value.

    An absurd digit count (``10**5000``) trips Python's int-to-text
    limit inside the shared validator's message, turning a typed
    refusal into a raw ``ValueError``; bounds are checked here first
    and the shared validator only ever sees in-range values.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number", code="bad_int")
    if value < minimum:
        raise ValidationError(f"{field} must be at least {minimum}", code="bad_int")
    if maximum is not None and value > maximum:
        raise ValidationError(f"{field} must be at most {maximum}", code="bad_int")
    return require_int(value, field=field, minimum=minimum, maximum=maximum)


@dataclass(frozen=True, slots=True)
class PricingRule:
    """Opt-in adjustments for a single quote, all percents whole numbers.

    ``weekend_uplift_percent`` (0 to 200) is added for each billable day
    starting on the weekend days the shop names in ``weekend_days``
    (weekday numbers, Monday 0 to Sunday 6), judged in the shop's
    ``weekend_timezone`` (an IANA name such as ``Africa/Cairo``); the
    two go together. Kitward does not assume Saturday and Sunday, and
    does not judge the weekend in UTC unless the shop names UTC.
    Named limit: a rule with an uplift but no named weekend still
    prices Saturday and Sunday in UTC, and every such quote says so
    in ``weekend_definition`` — shops whose weekend or timezone
    differs must name theirs or the wrong days are priced.
    ``long_rental_discount_percent``
    (0 to 90) comes off the rental subtotal, uplift included, when the
    hire bills at least ``long_rental_threshold_days`` days; the
    threshold must be at least 2 when set, and a long-rental discount
    with no threshold never applies. ``customer_discount_percent`` (0 to
    90) then comes off what remains after the long-rental discount, so
    the two discounts stack sequentially rather than adding up. The
    defaults change nothing: a default rule quotes the plain rental.
    """

    weekend_uplift_percent: int = 0
    long_rental_threshold_days: int | None = None
    long_rental_discount_percent: int = 0
    customer_discount_percent: int = 0
    weekend_days: tuple[int, ...] | None = None
    weekend_timezone: str | None = None

    def __post_init__(self) -> None:
        _checked_int(
            self.weekend_uplift_percent,
            field="weekend_uplift_percent",
            minimum=0,
            maximum=200,
        )
        if self.long_rental_threshold_days is not None:
            _checked_int(
                self.long_rental_threshold_days,
                field="long_rental_threshold_days",
                minimum=2,
            )
        _checked_int(
            self.long_rental_discount_percent,
            field="long_rental_discount_percent",
            minimum=0,
            maximum=90,
        )
        _checked_int(
            self.customer_discount_percent,
            field="customer_discount_percent",
            minimum=0,
            maximum=90,
        )
        if (self.weekend_days is None) != (self.weekend_timezone is None):
            raise ValidationError(
                "weekend_days and weekend_timezone go together: name the "
                "weekend days your shop keeps and your shop timezone",
                code="bad_pricing_rule",
            )
        if self.weekend_days is not None:
            days = tuple(self.weekend_days)
            if (
                not days
                or len(set(days)) != len(days)
                or any(
                    isinstance(day, bool) or not isinstance(day, int) or not 0 <= day <= 6
                    for day in days
                )
            ):
                raise ValidationError(
                    "weekend_days must name distinct weekdays, Monday 0 to Sunday 6",
                    code="bad_pricing_rule",
                )
            object.__setattr__(self, "weekend_days", tuple(sorted(days)))
            _checked_timezone(self.weekend_timezone)


WEEKDAY_NAMES = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)


def _checked_timezone(name: str | None) -> tzinfo:
    if not isinstance(name, str) or not name.strip():
        raise ValidationError(
            "weekend_timezone must be an IANA timezone name such as Africa/Cairo",
            code="bad_pricing_rule",
        )
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
        raise ValidationError(
            f"weekend_timezone {name!r} is not a known IANA timezone name",
            code="bad_pricing_rule",
        ) from exc


def weekend_definition(rule: PricingRule) -> str:
    """Name, at the read point, which days the uplift priced as weekend."""
    if rule.weekend_days is None:
        return (
            "Saturday and Sunday in UTC (named limit: name your shop "
            "weekend days and timezone, or the wrong days may be priced)"
        )
    names = " and ".join(WEEKDAY_NAMES[day] for day in rule.weekend_days)
    return f"{names} in {rule.weekend_timezone} (shop-entered)"


@dataclass(frozen=True, slots=True)
class RateBands:
    """Optional short-hire bands for one asset, all amounts in cents.

    ``hourly_rate_cents`` prices each started hour, ``half_day_rate_cents``
    covers a remainder of up to twelve hours (further hours add the hourly
    rate when one is set), and ``minimum_hours`` floors a sub-day hire at
    that many hourly units. Any field may be unset; all unset means the
    asset is plain daily, exactly as before bands existed. A minimum
    with no band to floor is refused, as is a non-positive band.
    """

    hourly_rate_cents: int | None = None
    half_day_rate_cents: int | None = None
    minimum_hours: int | None = None

    def __post_init__(self) -> None:
        for field, value in (
            ("hourly_rate_cents", self.hourly_rate_cents),
            ("half_day_rate_cents", self.half_day_rate_cents),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value <= 0
            ):
                raise ValidationError(
                    f"{field} must be a positive whole number of cents",
                    code="bad_rate_band",
                )
        if self.minimum_hours is not None:
            if (
                isinstance(self.minimum_hours, bool)
                or not isinstance(self.minimum_hours, int)
                or not 1 <= self.minimum_hours <= 24
            ):
                raise ValidationError(
                    "minimum_hours must be a whole number from 1 to 24",
                    code="bad_rate_band",
                )
            if self.hourly_rate_cents is None and self.half_day_rate_cents is None:
                raise ValidationError(
                    "minimum_hours needs an hourly or half-day rate to floor",
                    code="bad_rate_band",
                )

    @property
    def active(self) -> bool:
        return self.hourly_rate_cents is not None or self.half_day_rate_cents is not None


def checked_rate_bands(bands: object) -> RateBands | None:
    """Return ``bands`` if it is a :class:`RateBands` or ``None``."""
    if bands is None or isinstance(bands, RateBands):
        return bands
    raise ValidationError("rate bands must be RateBands", code="bad_rate_band")


def bands_from_row(row: Any) -> RateBands | None:
    """Stored bands from an asset or reservation-line row, or ``None``.

    A row with every band column unset (the default for assets registered
    before bands, and for plain daily assets) returns ``None`` so callers
    price it exactly as daily. A corrupt stored band raises the same
    typed refusal as a bad entered one, never a silent daily price.
    """
    hourly = row["hourly_rate_cents"]
    half_day = row["half_day_rate_cents"]
    minimum = row["minimum_hours"]
    if hourly is None and half_day is None and minimum is None:
        return None
    return RateBands(
        hourly_rate_cents=hourly,
        half_day_rate_cents=half_day,
        minimum_hours=minimum,
    )


def _remainder_cents(hours: int, daily_rate: int, bands: RateBands) -> int:
    """Cheapest band covering a part-day remainder, capped at the day rate.

    ``hours`` is started hours, already net of the grace on a multi-day
    hire. The minimum floors a sub-day hire only; the caller passes
    ``hours`` of 0 for a remainder inside the grace, which prices 0.
    """
    if hours <= 0:
        return 0
    candidates = [daily_rate]
    if bands.hourly_rate_cents is not None:
        candidates.append(hours * bands.hourly_rate_cents)
    if bands.half_day_rate_cents is not None:
        if hours <= 12:
            candidates.append(bands.half_day_rate_cents)
        elif bands.hourly_rate_cents is not None:
            candidates.append(bands.half_day_rate_cents + (hours - 12) * bands.hourly_rate_cents)
    return min(candidates)


def _banded_asset_cents(elapsed: timedelta, daily_rate: int, bands: RateBands) -> int:
    """One banded asset's rental for ``elapsed``, in cents.

    Whole 24-hour blocks bill the daily rate. A remainder after at least
    one whole day first spends the two-hour grace, then bills started
    hours at the cheapest band; a sub-day hire bills started hours from
    the first minute, floored at ``minimum_hours`` hourly units when a
    minimum is set. No remainder ever prices above the daily rate, so a
    banded hire never costs more than the plain daily quote.
    """
    full_days, remainder = divmod(elapsed, timedelta(days=1))
    if full_days and remainder <= GRACE:
        return full_days * daily_rate
    billable = remainder - GRACE if full_days else remainder
    hours = -(-billable // timedelta(hours=1))  # started hours, rounded up
    cents = _remainder_cents(int(hours), daily_rate, bands)
    if not full_days and bands.minimum_hours is not None:
        floor = (
            bands.minimum_hours * bands.hourly_rate_cents
            if bands.hourly_rate_cents is not None
            else bands.half_day_rate_cents or 0
        )
        cents = max(cents, min(floor, daily_rate))
    return full_days * daily_rate + cents


def checked_pricing_rule(rule: object) -> PricingRule | None:
    """Return ``rule`` if it is a :class:`PricingRule` or ``None``.

    Anything else is refused with a typed error rather than failing
    later with an attribute error halfway through a quote.
    """
    if rule is None or isinstance(rule, PricingRule):
        return rule
    raise ValidationError(
        "pricing rule must be a PricingRule",
        code="bad_pricing_rule",
    )


def _checked_amounts(values: Sequence[int], *, field: str) -> list[int]:
    """Validate a sequence of non-negative cent amounts, preserving order.

    A negative amount is refused without rendering it, for the same
    absurd-digit reason as :func:`_checked_int`.
    """
    checked: list[int] = []
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool) and value < 0:
            raise ValidationError(f"{field} must be at least 0", code="bad_money")
        checked.append(require_cents(value, field=field, minimum=0))
    return checked


def _checked_quote_inputs(
    days: int,
    daily_rates_cents: Sequence[int],
    deposits_cents: Sequence[int],
) -> tuple[int, list[int], list[int]]:
    """Validate a day count and the per-asset rates and deposits.

    ``daily_rates_cents`` and ``deposits_cents`` describe the same assets
    in the same order; a length mismatch is refused rather than silently
    pricing only the overlap.
    """
    checked_days = _checked_int(days, field="days", minimum=1)
    rates = _checked_amounts(daily_rates_cents, field="daily_rate_cents")
    deposits = _checked_amounts(deposits_cents, field="deposit_cents")
    if len(rates) != len(deposits):
        raise ValidationError(
            "daily_rates_cents and deposits_cents must align per asset",
            code="bad_quote",
        )
    return checked_days, rates, deposits


def quote(
    days: int,
    daily_rates_cents: Sequence[int],
    deposits_cents: Sequence[int],
) -> dict[str, int]:
    """Price ``days`` of hire for a set of assets.

    The rental total is the sum of the daily rates multiplied by the
    number of days, and the deposit total is the plain sum of the
    deposits, independent of the hire length.
    """
    checked_days, rates, deposits = _checked_quote_inputs(days, daily_rates_cents, deposits_cents)
    return {
        "days": checked_days,
        "rental_cents": checked_days * sum(rates),
        "deposit_cents": sum(deposits),
    }


def _weekend_block_count(starts_at: datetime, days: int, rule: PricingRule) -> int:
    """How many billable days start on the shop's named weekend days.

    Billable day ``i`` is the 24-hour block starting at
    ``starts_at + i * 24h``; that block is a weekend day when its start
    instant, in the shop's named timezone, falls on a named weekend
    day. Only the block start matters, not what the block spans: a
    hire starting Friday 09:00 for 26 hours bills one day starting
    Friday and earns no uplift even though it runs into Saturday,
    while a hire starting Saturday 23:00 for two hours bills its one
    minimum day starting Saturday and does. With no weekend named the
    named limit applies: Saturday and Sunday in UTC.
    """
    if rule.weekend_days is None:
        zone: tzinfo = timezone.utc
        weekend: tuple[int, ...] = (5, 6)
    else:
        zone = _checked_timezone(rule.weekend_timezone)
        weekend = rule.weekend_days
    return sum(
        1
        for offset in range(days)
        if (starts_at + timedelta(days=offset)).astimezone(zone).weekday() in weekend
    )


def quote_window(
    starts_at: datetime,
    ends_at: datetime,
    daily_rates_cents: Sequence[int],
    deposits_cents: Sequence[int],
    rule: PricingRule | None = None,
    bands: Sequence[RateBands | None] | None = None,
) -> dict[str, Any]:
    """Price the half-open window ``[starts_at, ends_at)`` for a set of assets.

    The day count comes from :func:`kitward.timeparse.billable_days` with
    the standard two-hour :data:`GRACE`, so quoting a window and billing
    the rental that fulfils it always agree.

    Without ``rule`` the result is exactly ``days``, ``rental_cents`` and
    ``deposit_cents``, priced plainly. With a rule the result also
    breaks the rental down into ``base_cents`` (days times the summed
    daily rates), ``weekend_uplift_cents`` and ``discount_cents``, with
    ``rental_cents`` the total after both. The uplift is charged per
    weekend billable day as defined by :func:`_weekend_block_count`:
    each such day adds ``weekend_uplift_percent`` of the summed daily
    rates, rounded half away from zero per weekend day. The
    long-rental discount then comes off base plus uplift when the day
    count reaches the rule's threshold, and the customer discount comes
    off what remains; each discount is rounded half away from zero, and
    the rental total never goes below zero. The deposit is never
    uplifted or discounted.
    """
    checked_rule = checked_pricing_rule(rule)
    for field, moment in (("starts_at", starts_at), ("ends_at", ends_at)):
        # A naive instant would be read in the host's local zone by the
        # weekend check, and a fractional second would be silently
        # dropped from the stored window the quote previews.
        if (
            not isinstance(moment, datetime)
            or moment.tzinfo is None
            or moment.utcoffset() is None
            or moment.microsecond
        ):
            raise ValidationError(f"{field} must be a timezone-aware whole second", code="bad_time")
    days = billable_days(starts_at, ends_at, grace=GRACE)
    checked_days, rates, deposits = _checked_quote_inputs(days, daily_rates_cents, deposits_cents)
    daily_total = sum(rates)
    base_cents = checked_days * daily_total
    if bands is not None:
        checked_bands = [checked_rate_bands(band) for band in bands]
        if len(checked_bands) != len(rates):
            raise ValidationError(
                "rate bands must align per asset with daily_rates_cents",
                code="bad_quote",
            )
        if any(band is not None and band.active for band in checked_bands):
            if checked_rule is not None:
                raise ValidationError(
                    "a pricing rule cannot combine with hourly/half-day rate "
                    "bands in one quote; quote the bands plainly or the rule "
                    "on daily rates",
                    code="bad_quote",
                )
            elapsed = ends_at - starts_at
            rental_cents = sum(
                _banded_asset_cents(elapsed, rate, band)
                if band is not None and band.active
                else checked_days * rate
                for rate, band in zip(rates, checked_bands, strict=True)
            )
            return {
                "days": checked_days,
                "base_cents": base_cents,
                "band_discount_cents": base_cents - rental_cents,
                "rental_cents": rental_cents,
                "deposit_cents": sum(deposits),
            }
    if checked_rule is None:
        return quote(days, daily_rates_cents, deposits_cents)
    weekend_days = _weekend_block_count(starts_at, checked_days, checked_rule)
    weekend_uplift_cents = weekend_days * percent_of(
        daily_total, checked_rule.weekend_uplift_percent
    )
    subtotal_cents = base_cents + weekend_uplift_cents
    threshold = checked_rule.long_rental_threshold_days
    long_rental_discount_cents = (
        percent_of(subtotal_cents, checked_rule.long_rental_discount_percent)
        if threshold is not None and checked_days >= threshold
        else 0
    )
    after_long_rental_cents = subtotal_cents - long_rental_discount_cents
    customer_discount_cents = percent_of(
        after_long_rental_cents, checked_rule.customer_discount_percent
    )
    result: dict[str, Any] = {
        "days": checked_days,
        "base_cents": base_cents,
        "weekend_uplift_cents": weekend_uplift_cents,
        "discount_cents": long_rental_discount_cents + customer_discount_cents,
        "rental_cents": max(0, after_long_rental_cents - customer_discount_cents),
        "deposit_cents": sum(deposits),
    }
    if checked_rule.weekend_uplift_percent:
        # Named at the read point: which days were priced as weekend,
        # and whether the shop named them or the limit did.
        result["weekend_definition"] = weekend_definition(checked_rule)
    return result


def priced_segment_cents(
    starts_at: datetime,
    days: int,
    daily_rate_cents: int,
    rule: PricingRule | None,
    *,
    long_discount_earned: bool = False,
) -> int:
    """Price one asset's remaining segment under a stored pricing rule.

    Same arithmetic as :func:`quote_window` for a single rate: weekend
    uplift per weekend billable day in the segment, then the
    long-rental discount when the original hire earned it (the segment
    alone may be shorter than the threshold), then the customer
    discount. A mid-rental swap reprices its remaining days with this,
    so a 10% customer discount credits 90, not 100, on a 20/day
    difference over five days.
    """
    checked_rule = checked_pricing_rule(rule)
    checked_days = _checked_int(days, field="days", minimum=0)
    rate = require_cents(daily_rate_cents, field="daily_rate_cents", minimum=0)
    base_cents = checked_days * rate
    if checked_rule is None or checked_days == 0:
        return base_cents
    weekend_days = _weekend_block_count(starts_at, checked_days, checked_rule)
    subtotal_cents = base_cents + weekend_days * percent_of(
        rate, checked_rule.weekend_uplift_percent
    )
    after_long_cents = subtotal_cents
    if long_discount_earned:
        after_long_cents -= percent_of(subtotal_cents, checked_rule.long_rental_discount_percent)
    return max(
        0,
        after_long_cents - percent_of(after_long_cents, checked_rule.customer_discount_percent),
    )


def late_charge_cents(days_late: int, daily_rates_cents: Sequence[int]) -> int:
    """Charge for returning assets ``days_late`` whole days past due.

    Each late day costs one day at each asset's daily rate. Zero late days
    (returned within the grace period) costs nothing, and a negative count
    is refused because it would mean charging for an early return.
    """
    checked_days = _checked_int(days_late, field="days_late", minimum=0)
    rates = _checked_amounts(daily_rates_cents, field="daily_rate_cents")
    return checked_days * sum(rates)
