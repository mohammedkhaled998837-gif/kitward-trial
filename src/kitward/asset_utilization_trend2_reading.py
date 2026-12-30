"""Reading an asset utilisation series: moment, sums, utilisation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from kitward.trend_support import (
    UTILIZATION_SPLIT_KEYS,
    moment_fn,
    shown_percent,
    utilization_percent,
)

Instant = datetime | str
UTC = timezone.utc


moment = moment_fn("explicit")


def sums(rows: list[dict[str, Any]]) -> dict[str, int]:
    keys = UTILIZATION_SPLIT_KEYS
    return {f"{key}_seconds": sum(row[f"{key}_seconds"] for row in rows) for key in keys}


def utilization(sums: Mapping[str, int]) -> float | None:
    return shown_percent(utilization_percent(sums["booked_seconds"], sums["exposure_seconds"]))
