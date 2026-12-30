"""Asset damage trend reading: direction, slope, halves and flags.

The report module loads the returned-rental cohort and assembles the
per-asset entries; this layer reads one monthly series -- the exact
least-squares slope of the monthly damage rate in percentage points
over returned months only, halves and momentum pooled damaged over
returns, extremes and streaks -- and names the deterministic flags
beside one asset's figures. A month with no returns has no rate,
never zero percent. Read-only arithmetic, no store access.
"""

from __future__ import annotations

from kitward.trend_support import pooled_rate_fn as _pooled_rate_fn
from kitward.trend_support import rate_reasons_fn as _rate_reasons_fn
from kitward.trend_support import rate_series_trend_fn as _rate_trend_fn
from kitward.trend_support import returns_direction

DIRECTIONS = (
    "strong_worsening",
    "worsening",
    "stable",
    "improving",
    "strong_improvement",
    "insufficient_data",
    "no_returns",
)


direction = returns_direction


pooled_rate = _pooled_rate_fn(("damaged",), "returns")

trend = _rate_trend_fn(
    numerator_keys=("damaged",),
    denominator_key="returns",
    names=(
        "returns damaged damage_rate_percent returned_months "
        "months_with_damage longest_damage_streak longest_clean_streak"
    ),
    direction_fn=direction,
    extra=lambda returns, damaged: {"clean": returns - damaged},
)


reasons = _rate_reasons_fn(
    "no_returns",
    lambda e: (
        (int(e["damaged"]) == 0, "no_damage"),
        (
            e["_exact_rate"] is not None and e["_exact_rate"] >= 25 and int(e["returns"]) >= 4,
            "high_damage_rate",
        ),
        (int(e["severe"]) > 0, "severe_damage"),
        (int(e["gross_cents"]) > 0 and int(e["net_cents"]) <= 0, "fully_credited"),
        (int(e["credits_cents"]) < 0 and int(e["net_cents"]) > 0, "credits_present"),
    ),
    tail=lambda e: (int(e["open_damaged"]) > 0, "open_damage"),
)
