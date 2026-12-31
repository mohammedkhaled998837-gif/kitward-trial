"""One trend registry: the four trend metrics, named once.

Monthly trend reports are one command -- ``report trend --metric M
--scope S [--rows]`` -- over four metrics: revenue, profit,
utilization (monthly, plus ``utilization-weekly``) and damage.
Each (metric, scope) pair maps to the report function and rows
function that serve it, plus the argument spec naming the options
that pair takes (window or ``--at``, filters, limit,
``life_years``, ``weeks``/``idle_threshold_percent`` for the weekly
utilization pair). A combination that never existed is refused by
name, listing the scopes the metric does have.

Seventeen former metrics (balance, booking, cancellation, charge,
demand, deposit, discount, insurance, invoice, late, lifetime,
maintenance, payment, profitability, tax, warranty and
working-capital) were removed: each topic already has an ordinary
report, and asking for a removed metric is refused by name with
the four remaining metrics and that ordinary report.

Argument spec tokens mirror the paired-report dispatch spec: ``W``
the ``--from``/``--to`` window positionally, ``A`` is
``as_of`` from ``--at``, ``C``/``D``/``G``/``K`` the customer, depot,
category and kit filters, ``L`` the row limit, and any other token
the option of that name. Report modules load lazily on first use.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kitward.errors import ValidationError
from kitward.store import Store

# Removed trend metrics and the ordinary report for the same topic.
REMOVED_METRICS: dict[str, str] = {
    "balance": "report balances",
    "booking": "report booking-funnel",
    "cancellation": "report booking-cancellations",
    "charge": "report revenue (charges by kind)",
    "demand": "report demand-patterns",
    "deposit": "report deposit-aging",
    "discount": "report discount-effectiveness",
    "insurance": "insurance list, insurance expiring and insurance coverage",
    "invoice": "invoice show",
    "late": "report late-returns",
    "lifetime": "report customer-lifetime",
    "maintenance": "report maintenance-costs",
    "payment": "report cash-flow",
    "profitability": "report customer-profitability",
    "tax": "report tax",
    "warranty": "warranty-claim summary",
    "working-capital": "report working-capital",
}

# (metric, scope) -> (module, spec, report function, rows function).
_TABLE: dict[tuple[str, str], tuple[str, str] | tuple[str, str, str, str]] = {
    ("damage", "asset"): (
        "trend.metrics.damage",
        "W D G L",
        "asset_damage_trend_report",
        "asset_damage_trend_rows",
    ),
    ("damage", "category"): (
        "trend.metrics.damage",
        "W D L",
        "category_damage_trend_report",
        "category_damage_trend_rows",
    ),
    ("damage", "customer"): (
        "trend.metrics.damage",
        "W C D G L",
        "customer_damage_trend_report",
        "customer_damage_trend_rows",
    ),
    ("damage", "depot"): (
        "trend.metrics.damage",
        "W G L",
        "depot_damage_trend_report",
        "depot_damage_trend_rows",
    ),
    ("damage", "kit"): (
        "trend.metrics.damage",
        "W K L",
        "kit_damage_trend_report",
        "kit_damage_trend_rows",
    ),
    ("profit", "asset"): (
        "trend.metrics.profit",
        "W life_years D G L",
        "asset_profit_trend_report",
        "asset_profit_trend_rows",
    ),
    ("profit", "category"): (
        "trend.metrics.profit",
        "W life_years G L",
        "category_profit_trend_report",
        "category_profit_trend_rows",
    ),
    ("profit", "customer"): (
        "trend.metrics.profit",
        "W life_years C L",
        "customer_profit_trend_report",
        "customer_profit_trend_rows",
    ),
    ("profit", "depot"): (
        "trend.metrics.profit",
        "W D L",
        "depot_profit_trend_report",
        "depot_profit_trend_rows",
    ),
    ("profit", "kit"): (
        "trend.metrics.profit",
        "W life_years K L",
        "kit_profit_trend_report",
        "kit_profit_trend_rows",
    ),
    ("revenue", "asset"): (
        "trend.metrics.revenue",
        "W D G L",
        "asset_revenue_trend_report",
        "asset_revenue_trend_rows",
    ),
    ("revenue", "category"): (
        "trend.metrics.revenue",
        "W G L",
        "category_revenue_trend_report",
        "category_revenue_trend_rows",
    ),
    ("revenue", "customer"): (
        "trend.metrics.revenue",
        "W C L",
        "revenue_trend_report",
        "revenue_trend_rows",
    ),
    ("revenue", "depot"): (
        "trend.metrics.revenue",
        "W D L",
        "depot_revenue_trend_report",
        "depot_revenue_trend_rows",
    ),
    ("revenue", "kit"): (
        "trend.metrics.revenue",
        "W K L",
        "kit_revenue_trend_report",
        "kit_revenue_trend_rows",
    ),
    ("utilization", "asset"): (
        "trend.metrics.utilization",
        "W D G L",
        "monthly_utilization_trend_report",
        "monthly_utilization_trend_rows",
    ),
    ("utilization", "category"): (
        "trend.metrics.utilization",
        "W G D L",
        "category_utilization_trend_report",
        "category_utilization_trend_rows",
    ),
    ("utilization", "depot"): (
        "trend.metrics.utilization",
        "W D G L",
        "depot_utilization_trend_report",
        "depot_utilization_trend_rows",
    ),
    ("utilization-weekly", "category"): (
        "trend.metrics.utilization",
        "A weeks G idle_threshold_percent",
        "utilization_trend",
        "utilization_trend_rows",
    ),
    ("utilization-weekly", "kit"): (
        "trend.metrics.utilization",
        "A K L",
        "kit_utilization_trend_report",
        "kit_utilization_trend_rows",
    ),
}

METRICS: tuple[str, ...] = tuple(sorted({metric for metric, _scope in _TABLE}))
SCOPES: tuple[str, ...] = tuple(sorted({scope for _metric, scope in _TABLE}))

# The defaults the old commands carried, applied when an option is
# absent so every caller gets the old behaviour.
_DEFAULTS: dict[str, Any] = {
    "life_years": 10,
    "weeks": 8,
    "idle_threshold_percent": 0,
}

_RENAMES = {
    "A": ("as_of", "at"),
    "L": ("limit", "limit"),
    "C": ("customer_code", "customer"),
    "D": ("depot_code", "depot"),
    "G": ("category_code", "category"),
    "K": ("kit_code", "kit"),
}


@dataclass(frozen=True)
class TrendEntry:
    """One registered trend report: its identity and its two readers."""

    metric: str
    scope: str
    module: str
    report: str
    rows: str
    spec: str


def scopes_for(metric: str) -> tuple[str, ...]:
    """The scopes one metric is registered under, empty if unknown."""
    return tuple(sorted(scope for name, scope in _TABLE if name == metric))


def entry_for(metric: str, scope: str) -> TrendEntry:
    """The entry for one combination, refused by name when absent."""
    found = _TABLE.get((metric, scope))
    if found is None:
        scopes = scopes_for(metric)
        if scopes:
            raise ValidationError(
                f"no trend report for metric {metric!r} by scope {scope!r}; "
                f"{metric} is available by: {', '.join(scopes)}",
                code="unknown_trend",
            )
        ordinary = REMOVED_METRICS.get(metric)
        if ordinary is not None:
            raise ValidationError(
                f"trend metric {metric!r} was removed; the trend metrics are "
                f"revenue, profit, utilization and damage, and the ordinary "
                f"report for {metric} is: {ordinary}",
                code="unknown_trend",
            )
        raise ValidationError(
            f"no trend report for metric {metric!r} by scope {scope!r}; "
            f"metrics are: {', '.join(METRICS)}",
            code="unknown_trend",
        )
    module, spec = found[0], found[1]
    report = found[2] if len(found) == 4 else f"{module}_report"
    rows = found[3] if len(found) == 4 else f"{module}_rows"
    return TrendEntry(metric, scope, module, report, rows, spec)


def registered() -> tuple[tuple[str, str], ...]:
    """Every registered (metric, scope) combination, sorted."""
    return tuple(sorted(_TABLE))


def run_trend(
    store: Store,
    metric: str,
    scope: str,
    *,
    rows: bool,
    options: Mapping[str, Any],
) -> Any:
    """Run one registered trend report, or its flat rows with ``rows``.

    ``options`` carries the union of trend options by name
    (``starts_at``, ``ends_at``, ``at``, ``customer``, ``depot``,
    ``category``, ``kit``, ``limit``, ``life_years``, ``weeks``,
    ``idle_threshold_percent``); the entry's spec picks the ones it takes, exactly
    as its old command did. A window report without both window
    ends is refused by name instead of guessing a window.
    """
    entry = entry_for(metric, scope)
    positional: list[Any] = [store]
    keywords: dict[str, Any] = {}
    for part in entry.spec.split():
        if part == "W":
            starts_at, ends_at = options.get("starts_at"), options.get("ends_at")
            if starts_at is None or ends_at is None:
                raise ValidationError(
                    f"trend --metric {metric} --scope {scope} needs --from and --to",
                    code="missing_window",
                )
            positional += [starts_at, ends_at]
        elif part in _RENAMES:
            name, option = _RENAMES[part]
            keywords[name] = options.get(option)
        else:
            keywords[part] = options.get(part, _DEFAULTS.get(part))
    module = importlib.import_module(f"kitward.{entry.module}")
    result = getattr(module, entry.report)(*positional, **keywords)
    return getattr(module, entry.rows)(result) if rows else result
