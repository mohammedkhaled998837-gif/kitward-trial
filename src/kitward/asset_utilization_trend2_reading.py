"""Reading an asset utilisation series: moment, sums, utilisation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kitward.scoped_trend_support import UTC as UTC
from kitward.trend_support import (
    UTILIZATION_SPLIT_KEYS,
    moment_fn,
    shown_percent,
    utilization_percent,
)
from kitward.trend_support import Instant as Instant

moment = moment_fn("explicit")


def sums(rows: list[dict[str, Any]]) -> dict[str, int]:
    keys = UTILIZATION_SPLIT_KEYS
    return {f"{key}_seconds": sum(row[f"{key}_seconds"] for row in rows) for key in keys}


def utilization(sums: Mapping[str, int]) -> float | None:
    return shown_percent(utilization_percent(sums["booked_seconds"], sums["exposure_seconds"]))
