"""Allocation support for depot transfer suggestions.

Split from :mod:`kitward.depot_transfer_suggestions` at the allocation
seam: exact presentation rounding, caller capacity-limit validation,
and the capped largest-remainder split of a category fleet across
depots. The report module keeps demand/supply assembly, suggestion
pairing, and the public report shapes.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

from kitward import depot_capacity
from kitward.errors import ValidationError
from kitward.store import Store


def rounded(value: Fraction, places: str) -> float:
    decimal = Decimal(value.numerator) / Decimal(value.denominator)
    return float(decimal.quantize(Decimal(places), rounding=ROUND_HALF_UP))


def checked_limits(
    store: Store, limits: Mapping[str, Mapping[str, int]] | None
) -> dict[str, dict[str, int]]:
    """Validate limits without ever rendering an absurd value.

    ``validate_limits`` formats offending values into its messages,
    which itself fails on integers with thousands of digits, so the
    shape and bounds are checked here first, silently.
    """
    if limits is None:
        return {}
    if isinstance(limits, Mapping):
        for per_category in limits.values():
            if isinstance(per_category, Mapping):
                for limit in per_category.values():
                    if isinstance(limit, bool) or not isinstance(limit, int):
                        raise ValidationError("limits must be whole numbers", code="bad_limits")
                    if limit < 0 or limit > 1_000_000_000:
                        raise ValidationError("limit out of range", code="bad_limits")
    return depot_capacity.validate_limits(store, limits)


def allocate(
    supply: int, weights: dict[int, int], caps: dict[int, int | None], order: list[int]
) -> dict[int, int]:
    """Split ``supply`` by weight, capped, largest remainder exact.

    ``order`` is depot ids in code order and breaks every tie. Depots
    absent from ``weights`` are not eligible and target zero. Capped
    depots are fixed at their cap and the rest is redistributed;
    when every eligible depot is capped the leftover is simply not
    allocated, so targets may sum below supply.
    """
    targets = {depot_id: 0 for depot_id in order}
    eligible = [depot_id for depot_id in order if depot_id in weights]
    remaining = supply
    while eligible and remaining > 0:
        total_weight = sum(weights[depot_id] for depot_id in eligible)
        if total_weight == 0:
            break
        shares = {
            depot_id: Fraction(remaining * weights[depot_id], total_weight) for depot_id in eligible
        }
        capped = [
            depot_id
            for depot_id in eligible
            if caps.get(depot_id) is not None and shares[depot_id] > caps[depot_id]  # type: ignore[operator]
        ]
        if not capped:
            floors = {depot_id: int(shares[depot_id]) for depot_id in eligible}
            leftover = remaining - sum(floors.values())
            ranked = sorted(
                eligible,
                key=lambda depot_id: (
                    -(shares[depot_id] - floors[depot_id]),
                    order.index(depot_id),
                ),
            )
            for depot_id in ranked[:leftover]:
                floors[depot_id] += 1
            for depot_id, amount in floors.items():
                targets[depot_id] += amount
            remaining = 0
            break
        for depot_id in capped:
            cap = caps[depot_id]
            assert cap is not None
            targets[depot_id] += cap
            remaining -= cap
            eligible.remove(depot_id)
    return targets
