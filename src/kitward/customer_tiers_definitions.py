"""Caller-supplied loyalty tier definitions, validated and normalised.

The ladder lives with the caller (see the ``customer_tiers`` module
docstring for the no-table design); this layer checks each raw mapping
and returns the tiers sorted lowest first, or refuses the definition
typed, so placement only ever sees a sound ladder. It also owns the
exact percentage presentation used for upgrade progress.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.validation import _shown_value, reject_unknown_fields, require_code, require_int

__all__ = [
    "MAX_MIN_RENTALS",
    "MAX_TIERS",
    "TIER_FIELDS",
    "percent",
    "validate_tiers",
]

MAX_TIERS = 20
MAX_MIN_RENTALS = 1_000_000
TIER_FIELDS = ("name", "min_rentals", "min_spend_cents")


def percent(part: int, total: int) -> float:
    """``part`` as a percentage of ``total``, two decimals, half-up.

    A zero threshold is already met, so it reads as a full 100 rather
    than a division by zero; ratios above the threshold cap at 100 so
    one axis cannot mask the other.
    """
    if total <= 0 or part >= total:
        return 100.0
    if part <= 0:
        return 0.0
    return float((Decimal(part * 100) / Decimal(total)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def validate_tiers(tiers: Mapping[str, Any]) -> dict[str, Any]:
    """Check a tier definition mapping and return it normalised.

    Tiers come back sorted lowest first. Names are codes and must be
    unique; thresholds are non-negative whole numbers, spend capped at
    a storable amount; at least one threshold per tier must be
    positive (a tier everyone holds by existing is not a tier), and
    the ladder must strictly rise as described in the module
    docstring. Stores nothing.
    """
    if not isinstance(tiers, Mapping):
        raise ValidationError(
            f"tiers must map 'tiers' to a list of tier definitions, got {_shown_value(tiers)}",
            code="bad_tiers",
        )
    reject_unknown_fields(dict(tiers), ("tiers",), where="tiers")
    raw_tiers = tiers.get("tiers")
    if not isinstance(raw_tiers, list) or not raw_tiers:
        raise ValidationError("tiers must list at least one tier", code="bad_tiers")
    if len(raw_tiers) > MAX_TIERS:
        raise ValidationError(
            f"tiers lists {len(raw_tiers)} tiers, at most {MAX_TIERS} are supported",
            code="bad_tiers",
        )
    normalised: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_tiers:
        if not isinstance(raw, Mapping):
            raise ValidationError(
                f"each tier must be a mapping, got {_shown_value(raw)}", code="bad_tiers"
            )
        reject_unknown_fields(dict(raw), TIER_FIELDS, where="tier")
        missing = [field for field in TIER_FIELDS if field not in raw]
        if missing:
            raise ValidationError(f"tier is missing fields: {', '.join(missing)}", code="bad_tiers")
        name = require_code(raw["name"], field="tier name")
        if name in seen:
            raise ValidationError(f"tiers list {name!r} more than once", code="duplicate_tier")
        seen.add(name)
        min_rentals = require_int(
            raw["min_rentals"], field="min_rentals", minimum=0, maximum=MAX_MIN_RENTALS
        )
        min_spend = require_storable_cents(
            require_cents(raw["min_spend_cents"], field="min_spend_cents", minimum=0),
            field="min_spend_cents",
        )
        if min_rentals == 0 and min_spend == 0:
            raise ValidationError(
                f"tier {name!r} demands nothing; at least one threshold must be positive",
                code="bad_tiers",
            )
        normalised.append({"name": name, "min_rentals": min_rentals, "min_spend_cents": min_spend})
    normalised.sort(key=lambda tier: (tier["min_spend_cents"], tier["min_rentals"]))
    for lower, higher in pairwise(normalised):
        rises = (
            higher["min_rentals"] >= lower["min_rentals"]
            and higher["min_spend_cents"] >= lower["min_spend_cents"]
            and (
                higher["min_rentals"] > lower["min_rentals"]
                or higher["min_spend_cents"] > lower["min_spend_cents"]
            )
        )
        if not rises:
            raise ValidationError(
                f"tier {higher['name']!r} does not demand at least as much as "
                f"{lower['name']!r} on both thresholds",
                code="tier_order",
            )
    return {"tiers": normalised, "tier_count": len(normalised)}
