"""Revenue concentration (HHI) by customer, category and depot.

The report is read-only and uses a half-open window
``[starts_at, ends_at)``. A charge belongs to the window in which it
was created, matching :func:`kitward.reports.revenue`. Customer
figures come from :func:`kitward.customer_profitability` and category
and depot figures from :func:`kitward.revenue_by_category`, so every
dimension reconciles cent-for-cent with those reports and with the
window total: a charge is attributed whole to its rental's customer,
and split evenly across the rental's reservation lines for category
and depot (truncating division, sign-carrying remainder to the first
line by depot then asset code). A rental with no lines lands in
``unattributed`` for category and depot, and that bucket counts as an
entity here rather than being dropped, so the shares still sum to
the whole window.

The headline concentration basis is *gross* billed revenue (positive
charges). Gross is never negative for an entity, so shares sum to
exactly one and the Herfindahl-Hirschman index

    HHI = 10,000 * sum(share_i ** 2)

is always well defined when any gross revenue exists. Credits and
net cents are reported beside gross in every row, and a net-basis
HHI is included only when it is meaningful: the window net total is
positive and no entity's net is negative. Otherwise ``net_hhi`` is
``None`` with a named reason, because squaring a negative share
would inflate the index for a reason that has nothing to do with
concentration. ``net_share_percent`` per entity is ``None`` when the
window net total is not positive.

HHI bands follow the usual antitrust thresholds, judged on the
exact fraction rather than the rounded presentation: below 1,500
``unconcentrated``, 1,500 to 2,500 ``moderately_concentrated``,
above 2,500 ``highly_concentrated``, and ``no_revenue`` when the
window holds no gross revenue at all. The effective number of
entities is ``1 / sum(share_i ** 2)`` -- the count of equal-sized
entities that would give the same HHI. The normalised HHI rescales
the index between the equal-share floor for the active entity count
and the single-entity ceiling, as a percentage; a single active
entity is 100. The Gini coefficient is computed over every shown
entity's gross, including zero-revenue registered entities, so it
describes inequality across the register, not only among earners;
the active count is reported beside it.

Top-1/3/5/10 gross shares and the entity counts needed to reach
50, 80 and 90 percent of gross revenue (the Pareto counts) are
exact. Entities rank by gross descending, then net descending, then
code, so ties are deterministic. ``limit`` caps the entity rows per
dimension after ranking; every metric and total still covers all
entities. All percentages and indices are exact fractions presented
to two decimals, half-up; rounded shares may sum to 99.99 or 100.01
while the cents reconcile exactly.

Category and depot are the register's current values, as in the
breakdown underneath: reclassifying an asset moves its past revenue.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from fractions import Fraction
from typing import Any

from kitward import customer_profitability, revenue_by_category
from kitward.errors import ValidationError
from kitward.revenue_concentration_support import checked_limit as _checked_limit
from kitward.revenue_concentration_support import dimension as _dimension
from kitward.store import Store

Instant = datetime | str

DIMENSIONS = ("customer", "category", "depot")

__all__ = [
    "DIMENSIONS",
    "Instant",
    "concentration_report",
    "concentration_rows",
    "dimension_concentration",
]


def _customer_entities(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "code": str(row["customer_code"]),
            "name": str(row["name"]),
            "blocked": bool(row["blocked"]),
            "gross_cents": int(row["gross_revenue_cents"]),
            "credits_cents": int(row["credits_cents"]),
            "net_cents": int(row["net_cents"]),
            "charge_count": int(row["charge_count"]),
            "rental_count": int(row["rental_count"]),
        }
        for row in report["customers"]
    ]


def _breakdown_entities(rows: list[dict[str, Any]], code_key: str) -> list[dict[str, Any]]:
    entities = []
    for row in rows:
        entity: dict[str, Any] = {
            "code": str(row[code_key]),
            "name": str(row["name"]),
            "gross_cents": int(row["gross_cents"]),
            "credits_cents": int(row["credits_cents"]),
            "net_cents": int(row["total_cents"]),
            "charge_count": int(row["charge_count"]),
            "rental_count": int(row["rental_count"]),
        }
        if "active" in row:
            entity["active"] = row["active"]
        entities.append(entity)
    return entities


def concentration_report(
    store: Store,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """Revenue concentration by customer, category and depot.

    Read-only. See the module docstring for the gross basis, the
    net-HHI availability rule and the counting rules. Instants may
    be aware datetimes or ISO-8601 text with an offset; fractional
    seconds and reversed or empty windows are refused by the
    reports underneath. ``limit`` caps entity rows per dimension.
    """
    checked_limit = _checked_limit(limit)
    profitability = customer_profitability.customer_profitability(store, starts_at, ends_at)
    breakdown = revenue_by_category.revenue_breakdown(store, starts_at, ends_at)
    totals = breakdown["totals"]

    dimensions: dict[str, dict[str, Any]] = {}
    exact_hhi: dict[str, Fraction | None] = {}
    dimensions["customer"], exact_hhi["customer"] = _dimension(
        "customer",
        _customer_entities(profitability),
        registered_count=int(profitability["totals"]["customer_count"]),
        limit=checked_limit,
    )
    dimensions["category"], exact_hhi["category"] = _dimension(
        "category",
        _breakdown_entities(breakdown["by_category"], "category_code"),
        registered_count=int(totals["category_count"]),
        limit=checked_limit,
    )
    dimensions["depot"], exact_hhi["depot"] = _dimension(
        "depot",
        _breakdown_entities(breakdown["by_depot"], "depot_code"),
        registered_count=int(totals["depot_count"]),
        limit=checked_limit,
    )

    most_concentrated: str | None = None
    for name in DIMENSIONS:
        value = exact_hhi[name]
        if value is not None and (
            most_concentrated is None or value > (exact_hhi[most_concentrated] or Fraction(0))
        ):
            most_concentrated = name

    return {
        "starts_at": breakdown["starts_at"],
        "ends_at": breakdown["ends_at"],
        "totals": {
            "gross_cents": int(totals["gross_cents"]),
            "credits_cents": int(totals["credits_cents"]),
            "net_cents": int(totals["total_cents"]),
            "charge_count": int(totals["charge_count"]),
            "rental_count": int(totals["rental_count"]),
            "unattributed_cents": int(totals["unattributed_cents"]),
        },
        "dimensions": dimensions,
        "most_concentrated_dimension": most_concentrated,
    }


def dimension_concentration(
    store: Store,
    dimension: str,
    starts_at: Instant,
    ends_at: Instant,
    *,
    limit: int | None = None,
) -> dict[str, Any]:
    """One dimension's concentration, with the window.

    An unknown dimension is ``bad_choice``, never an empty report:
    a mistyped name must not read as an unconcentrated business.
    """
    if dimension not in DIMENSIONS:
        raise ValidationError(
            f"dimension must be one of {', '.join(DIMENSIONS)}",
            code="bad_choice",
        )
    report = concentration_report(store, starts_at, ends_at, limit=limit)
    return {
        "starts_at": report["starts_at"],
        "ends_at": report["ends_at"],
        "totals": report["totals"],
        **report["dimensions"][dimension],
    }


def concentration_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Flatten a concentration report to one row per dimension entity.

    Refuses mappings that did not come from
    :func:`concentration_report`, so a hand-built dict cannot be
    rendered as if it were measured.
    """
    dimensions = report.get("dimensions") if isinstance(report, Mapping) else None
    if not isinstance(dimensions, Mapping) or not all(
        isinstance(dimensions.get(name), Mapping)
        and isinstance(dimensions[name].get("entities"), list)
        and all(
            isinstance(row, Mapping) and "code" in row and "gross_cents" in row
            for row in dimensions[name]["entities"]
        )
        for name in DIMENSIONS
    ):
        raise ValidationError("report did not come from concentration_report", code="bad_report")
    rows: list[dict[str, Any]] = []
    for name in DIMENSIONS:
        for row in dimensions[name]["entities"]:
            rows.append({"dimension": name, **dict(row)})
    return rows
