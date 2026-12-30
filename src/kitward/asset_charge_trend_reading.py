"""Asset charge trend reading: boundary checks and trend figures."""

from __future__ import annotations

from datetime import datetime

from kitward import markers
from kitward.trend_support import Instant as Instant
from kitward.trend_support import decorate_series_fn as _decorate_fn
from kitward.trend_support import money_reasons_fn as _reasons_fn
from kitward.trend_support import rates_fn as _rates_fn
from kitward.trend_support import series_trend_fn as _series_trend_fn


def checked_moment(value: Instant, *, field: str) -> datetime:
    """One whole-second aware instant; a broken tzinfo refuses typed."""
    return markers.checked_moment(
        value,
        field=field,
        none="must be an instant",
        dot="must not carry fractional seconds",
        offsetless="must carry a UTC offset",
        offset_range=True,
        broken="refuse",
    )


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
