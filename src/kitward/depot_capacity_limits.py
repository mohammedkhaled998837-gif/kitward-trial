"""Caller-supplied depot capacity limits, checked and normalised.

The limits mapping itself lives with the caller, like discount codes
do; this layer only proves it names real depots and categories with
whole-number limits, so a mistyped code cannot masquerade as an
empty yard. Stores nothing.
"""

from __future__ import annotations

from collections.abc import Mapping

from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.validation import require_code, require_int

MAX_LIMIT = 1_000_000_000


def validate_limits(
    store: Store, limits: Mapping[str, Mapping[str, int]]
) -> dict[str, dict[str, int]]:
    """Check a limits mapping and return it normalised.

    Codes are trimmed; the same depot or category named twice after
    trimming, a limit that is not a whole number of at least zero, and
    a depot or category that does not exist are all refused. Stores
    nothing.
    """
    if not isinstance(limits, Mapping):
        raise ValidationError(
            f"limits must map depot codes to category limits, got {limits!r}",
            code="bad_limits",
        )
    normalised: dict[str, dict[str, int]] = {}
    for depot_code, per_category in limits.items():
        depot = require_code(depot_code, field="depot code")
        if depot in normalised:
            raise ValidationError(
                f"limits list depot {depot!r} more than once", code="duplicate_depot"
            )
        if not isinstance(per_category, Mapping):
            raise ValidationError(
                f"limits for depot {depot!r} must map category codes to limits, "
                f"got {per_category!r}",
                code="bad_limits",
            )
        cleaned: dict[str, int] = {}
        for category_code, limit in per_category.items():
            category = require_code(category_code, field="category code")
            if category in cleaned:
                raise ValidationError(
                    f"limits for depot {depot!r} list category {category!r} more than once",
                    code="duplicate_category",
                )
            cleaned[category] = require_int(
                limit, field=f"limit for {depot}/{category}", minimum=0, maximum=MAX_LIMIT
            )
        normalised[depot] = cleaned

    known_depots = {str(row["code"]) for row in store.fetch_all("SELECT code FROM depots")}
    unknown_depots = sorted(set(normalised) - known_depots)
    if unknown_depots:
        raise NotFoundError(
            f"no depot with code {', '.join(repr(code) for code in unknown_depots)}",
            code="depot_not_found",
        )
    known_categories = {str(row["code"]) for row in store.fetch_all("SELECT code FROM categories")}
    unknown_categories = sorted(
        {category for per_category in normalised.values() for category in per_category}
        - known_categories
    )
    if unknown_categories:
        raise NotFoundError(
            f"no category with code {', '.join(repr(code) for code in unknown_categories)}",
            code="category_not_found",
        )
    return normalised
