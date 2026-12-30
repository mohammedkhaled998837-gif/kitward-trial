"""Support layer for kit bundle pricing previews.

Bundle-price validation and the exact arithmetic the preview is
presented with: resolving the proposed bundle daily rate, allocating
each side's rental total across components by largest remainder, the
saving percentage at two places, and shaping one side of the
comparison. The preview assembly itself lives in
:mod:`kitward.kit_pricing`.
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.money import percent_of


def bundle_daily_rate(
    component_daily_cents: int,
    bundle_percent: int | None,
    bundle_daily_rate_cents: int | None,
) -> tuple[int, dict[str, Any]]:
    """Validate the proposed bundle price and resolve its daily rate.

    Exactly one pricing kind must be proposed. Bounds are checked
    without rendering the offending value, so an absurd digit count
    is a typed refusal rather than a formatting crash.
    """
    if (bundle_percent is None) == (bundle_daily_rate_cents is None):
        raise ValidationError(
            "propose exactly one of bundle_percent or bundle_daily_rate_cents",
            code="bad_bundle_price",
        )
    if bundle_percent is not None:
        if (
            isinstance(bundle_percent, bool)
            or not isinstance(bundle_percent, int)
            or not 1 <= bundle_percent <= 90
        ):
            raise ValidationError(
                "bundle_percent must be a whole percent from 1 to 90",
                code="bad_bundle_price",
            )
        daily = component_daily_cents - percent_of(component_daily_cents, bundle_percent)
        return daily, {"kind": "percent", "percent": bundle_percent, "daily_rate_cents": daily}
    assert bundle_daily_rate_cents is not None
    if (
        isinstance(bundle_daily_rate_cents, bool)
        or not isinstance(bundle_daily_rate_cents, int)
        or not 0 <= bundle_daily_rate_cents <= MAX_AMOUNT_CENTS
    ):
        raise ValidationError(
            "bundle_daily_rate_cents must be non-negative storable cents",
            code="bad_bundle_price",
        )
    return bundle_daily_rate_cents, {
        "kind": "fixed_daily",
        "percent": None,
        "daily_rate_cents": bundle_daily_rate_cents,
    }


def allocate(total_cents: int, weights: list[int]) -> list[int]:
    """Split ``total_cents`` by weight, largest remainder, exact sum.

    Shares are exact fractions; the leftover cents go one each to the
    largest fractional remainders, ties to the earliest component
    (components arrive in code order). All-zero weights share equally.
    """
    if not weights:
        return []
    effective = weights if any(weights) else [1] * len(weights)
    weight_total = sum(effective)
    shares = [Fraction(total_cents * weight, weight_total) for weight in effective]
    allocated = [share.numerator // share.denominator for share in shares]
    leftover = total_cents - sum(allocated)
    order = sorted(
        range(len(weights)),
        key=lambda index: (-(shares[index] - allocated[index]), index),
    )
    for index in order[:leftover]:
        allocated[index] += 1
    return allocated


def percent_2dp(part: int, whole: int) -> float | None:
    """``part`` as a percentage of ``whole``, half-up at two places."""
    if whole == 0:
        return None
    scaled = Fraction(part * 10000, whole)
    rounded = (scaled.numerator * 2 + scaled.denominator) // (2 * scaled.denominator)
    if scaled < 0 and scaled.denominator != 1:
        # Floor division above rounds half up for positives; mirror it
        # so a negative saving rounds half away from zero.
        magnitude = Fraction(-part * 10000, whole)
        rounded = -(
            (magnitude.numerator * 2 + magnitude.denominator) // (2 * magnitude.denominator)
        )
    return rounded / 100


def side(quoted: dict[str, int], daily_rate_cents: int) -> dict[str, Any]:
    return {
        "daily_rate_cents": daily_rate_cents,
        "base_cents": quoted.get("base_cents", quoted["rental_cents"]),
        "weekend_uplift_cents": quoted.get("weekend_uplift_cents", 0),
        "discount_cents": quoted.get("discount_cents", 0),
        "rental_cents": quoted["rental_cents"],
        "deposit_cents": quoted["deposit_cents"],
        "upfront_cents": quoted["rental_cents"] + quoted["deposit_cents"],
    }
