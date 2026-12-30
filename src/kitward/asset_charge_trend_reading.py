"""Asset charge trend reading: boundary checks and trend figures."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from kitward.errors import ValidationError
from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import moment as _moment
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn

Instant = datetime | str


def checked_moment(value: Instant, *, field: str) -> datetime:
    """One whole-second aware instant; a broken tzinfo refuses typed."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        refusal = f"{field} must carry a UTC offset"
        try:
            offset = value.utcoffset()
        except Exception as exc:  # a broken tzinfo must not crash raw
            raise ValidationError(refusal, code="bad_time") from exc
        if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(
            hours=24
        ):
            raise ValidationError(refusal, code="bad_time")
        try:
            value.astimezone(timezone.utc)
        except OverflowError as exc:
            raise ValidationError(
                f"{field} is outside the representable range", code="bad_time"
            ) from exc
    return _moment(value, field=field)


trend = _series_trend_fn(value_key="extras_cents", count_key="charge_count", label="extras")


_rates = _rates_fn(
    "credit_rate_percent=credits_cents/gross_charges_cents",
    "extras_share_of_net_percent=@/net_charges_cents",
    "average_net_per_charge_cents=net_charges_cents/#charge_count",
)


decorate = _decorate_fn("extras_cents", "extras", _rates)


reasons = _reasons_fn(
    ("charge_count", "extras_rising", "extras_falling", "no_charges"),
    lambda e: (
        (
            int(e["gross_charges_cents"]) > 0
            and int(e["credits_cents"]) * 10 > int(e["gross_charges_cents"]),
            "credits_heavy",
        ),
        (
            int(e["net_charges_cents"]) > 0
            and int(e["extras_cents"]) * 2 > int(e["net_charges_cents"]),
            "extras_heavy",
        ),
        (bool(e["damage_charge_count"]), "damage_present"),
        (bool(e["late_charge_count"]), "late_present"),
    ),
    "charges_after_retirement",
)
