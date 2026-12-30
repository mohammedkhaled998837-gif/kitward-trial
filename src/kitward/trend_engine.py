"""One trend engine: every trend report is a small definition.

A report definition names its metric, its scope and -- explicitly --
its attribution rule: how a booking's figures land in the scope.
The discount family shows why the rule is a parameter, not an
assumption: asset and kit split the quote in proportion to list
share (a shared component then counts in full in every kit),
category and depot split it evenly across lines with the remainder
to the first line, and the customer takes the whole booking.

Each report module defines one :class:`TrendSpec` and binds its
public report and rows readers through the engine, so the command
names and outputs stay exactly what they were while the definition
-- metric, scope, attribution -- sits in one readable place.
Definitions register under ``(metric, scope)``; registering the
same pair twice is refused, so two reports can never silently
claim one identity.

The deposit family lives in this same engine: each deposit
report is a small :class:`DepositSpec` definition (metric,
scope, explicit attribution rule) and the engine owns
everything after its cohort loader -- month decoration, trend
fit, derived entry figures, reasons, ranking and totals, in
the exact key order the reports have always emitted. Its
attribution genuinely differs by scope: asset and kit split
custody over a rental's lines in proportion to each line's
snapshotted ``deposit_cents`` (a kit share lands in full in
every kit holding the asset, so kit figures are attributed,
never a partition; opening custody carries into month-end
balances), category and depot split it evenly over the lines
with the sign-carrying remainder to the first line (movement
inside the window only, no opening balance), and the customer
takes each custody payment row whole (opening custody plus
taken less refunded is the closing custody, beside the held
stock at the window end).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from kitward.asset_deposit_trend_reading import decorate as _custody_decorate
from kitward.asset_deposit_trend_reading import reasons as _asset_reasons
from kitward.asset_deposit_trend_reading import trend as _custody_trend
from kitward.customer_deposit_trend_reading import decorate as _customer_decorate
from kitward.customer_deposit_trend_reading import reasons as _customer_reasons
from kitward.customer_deposit_trend_reading import trend as _customer_trend
from kitward.depot_deposit_trend_cohort import SUM_KEYS as _MOVEMENT_SUM_KEYS
from kitward.depot_deposit_trend_reading import decorate as _movement_decorate
from kitward.depot_deposit_trend_reading import reasons as _depot_reasons
from kitward.depot_deposit_trend_reading import trend as _movement_trend
from kitward.pricing import GRACE
from kitward.scoped_trend_support import (
    aggregate_setup,
    blank_month_cells,
    finish_seen_counts,
    month_seen_sets,
    scoped_blank_month_fn,
    split_parts,
)
from kitward.scoped_trend_support import deposit_reasons as _movement_reasons
from kitward.scoped_trend_support import money_direction_counts as _direction_counts
from kitward.scoped_trend_support import per_unit as _per_unit
from kitward.scoped_trend_support import rank_entries as _rank_entries
from kitward.scoped_trend_support import scoped_money_reasons_fn as _reasons_fn
from kitward.scoped_trend_support import totals_head as _totals_head
from kitward.scoped_trend_support import totals_sums as _totals_sums
from kitward.store import Store
from kitward.timeparse import billable_days, parse_instant
from kitward.trend_support import CohortWindow, TrendCall, trend_report
from kitward.trend_support import discount_band as _discount_band
from kitward.trend_support import percent as _percent
from kitward.trend_support import rounded as _rounded

__all__ = [
    "DISCOUNT_BANDS",
    "DISCOUNT_SUM_KEYS",
    "DepositSpec",
    "TrendSpec",
    "closing_totals",
    "discount_add_share",
    "discount_blank_month",
    "even_split_discount_cohort",
    "finish_custody",
    "finish_customer",
    "finish_movement",
    "register",
    "registered_specs",
    "run_trend",
    "spec_for",
    "spec_report",
    "spec_rows",
    "trend_rows",
]

# (call) -> report mapping, in the report's own key order.
Build = Callable[[TrendCall], dict[str, Any]]
# (report mapping) -> one row per entry-month.
Rows = Callable[[Mapping[str, Any]], list[dict[str, Any]]]


@dataclass(frozen=True)
class TrendSpec:
    """One trend report definition: metric, scope, attribution.

    ``attribution`` names how a booking's figures land in the
    scope (``proportional_list``, ``even_split``, ``whole_booking``
    and the like); it is part of the definition because reports
    that differ only by scope may still attribute differently.
    ``options`` are the keyword options the report accepts, in
    order, exactly as its command has always taken them.
    """

    metric: str
    scope: str
    attribution: str
    report_name: str
    doc: str
    options: tuple[str, ...]
    build: Build
    rows: Rows


_SPECS: dict[tuple[str, str], TrendSpec] = {}


def register(spec: TrendSpec) -> TrendSpec:
    """Register one report definition under its (metric, scope)."""
    key = (spec.metric, spec.scope)
    if key in _SPECS:
        raise ValueError(f"trend report already registered: {key[0]} by {key[1]}")
    _SPECS[key] = spec
    return spec


def spec_for(metric: str, scope: str) -> TrendSpec:
    """The registered definition for one metric and scope."""
    return _SPECS[(metric, scope)]


def registered_specs() -> tuple[TrendSpec, ...]:
    """Every registered definition, in registration order."""
    return tuple(_SPECS.values())


def run_trend(spec: TrendSpec, call: TrendCall) -> dict[str, Any]:
    """Run one report definition on one call."""
    return spec.build(call)


def trend_rows(spec: TrendSpec, report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One row per entry-month of a report built from ``spec``."""
    return spec.rows(report)


def spec_report(spec: TrendSpec) -> Callable[..., dict[str, Any]]:
    """Bind a definition's public report reader through the engine.

    The generated function keeps the report's name, docstring and
    written signature -- store, window, then the definition's
    options keyword-only at their defaults.
    """

    def build(call: TrendCall) -> dict[str, Any]:
        return run_trend(spec, call)

    build.__name__ = spec.report_name
    build.__qualname__ = spec.report_name
    build.__doc__ = spec.doc
    return trend_report(*spec.options)(build)


def spec_rows(spec: TrendSpec) -> Rows:
    """Bind a definition's public rows reader through the engine."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        return trend_rows(spec, report)

    rows.__name__ = spec.report_name.removesuffix("_report") + "_rows"
    rows.__qualname__ = rows.__name__
    rows.__doc__ = spec.rows.__doc__
    return rows


# The even-split discount month shape, shared by the category and
# depot scopes: depth bands per line share, gross discount and
# gross uplift beside the net, a no-list share in neither.
DISCOUNT_BANDS = ("premium", "none", "shallow", "standard", "deep", "extreme", "no_list")
DISCOUNT_SUM_KEYS = (
    "list_cents",
    "quoted_cents",
    "discount_cents",
    "gross_discount_cents",
    "gross_uplift_cents",
    "reservation_count",
    "discounted_count",
    "premium_count",
    "full_price_count",
    "no_list_count",
    "line_days",
)

discount_blank_month = scoped_blank_month_fn(DISCOUNT_SUM_KEYS, ("customer_count", "asset_count"))


def discount_add_share(cell: dict[str, Any], list_cents: int, quoted: int, days: int) -> str:
    """One line share (or a line-less whole) into a month cell."""
    discount = list_cents - quoted
    band = _discount_band(list_cents, discount)
    cell["list_cents"] += list_cents
    cell["quoted_cents"] += quoted
    cell["discount_cents"] += discount
    if band != "no_list":
        cell["gross_discount_cents"] += max(0, discount)
        cell["gross_uplift_cents"] += max(0, -discount)
    cell["reservation_count"] += 1
    cell["discounted_count"] += band in ("shallow", "standard", "deep", "extreme")
    cell["premium_count"] += band == "premium"
    cell["full_price_count"] += band == "none"
    cell["no_list_count"] += band == "no_list"
    cell["line_days"] += days
    return band


def even_split_discount_cohort(
    store: Store,
    cohort: CohortWindow,
    *,
    scope: str,
    cross_filter: str | None,
) -> dict[str, Any]:
    """Discount cohort under the even-split attribution rule.

    The category and depot discount trends share this loader: the
    stored quote splits evenly across a booking's lines, the
    sign-carrying remainder to the first line by depot then asset
    code, and each line's discount (its list less its quoted
    share) lands in the line's category or depot. ``cross_filter``
    narrows scope by the other register value (depot for the
    category report, category for the depot report); excluded
    shares total beside scope as out-of-scope and line-less
    bookings as unattributed, so scope + out-of-scope +
    unattributed equals every window booking exactly. The
    category scope also flags categories whose retired or lost
    assets still discounted.
    """
    if scope not in ("category", "depot"):
        raise ValueError(f"even-split discount scope must be category or depot: {scope!r}")
    start_text, end_text, segments = cohort
    blank, monthly, scope_reservations_by_month, window_reservations = aggregate_setup(segments)
    lines_by_reservation: dict[int, list[tuple[int, int, str, str, int]]] = {}
    for row in store.fetch_all(
        """
        SELECT rl.reservation_id, rl.asset_id, a.category_id, a.depot_id,
               a.status, d.code AS depot_code, c.code AS category_code,
               rl.daily_rate_cents
        FROM reservation_lines rl
        JOIN assets a ON a.id = rl.asset_id
        JOIN depots d ON d.id = a.depot_id
        JOIN categories c ON c.id = a.category_id
        WHERE rl.reservation_id IN (SELECT id FROM reservations
            WHERE created_at >= ? AND created_at < ?)
        ORDER BY rl.reservation_id, d.code, a.code
        """,
        (start_text, end_text),
    ):
        group_id = int(row["category_id"] if scope == "category" else row["depot_id"])
        cross_code = str(row["depot_code"] if scope == "category" else row["category_code"])
        line = (
            int(row["asset_id"]),
            group_id,
            cross_code,
            str(row["status"]),
            int(row["daily_rate_cents"]),
        )
        lines_by_reservation.setdefault(int(row["reservation_id"]), []).append(line)
    bands: dict[int, dict[str, int]] = {}
    group_reservations: dict[int, set[int]] = {}
    group_assets: dict[int, set[int]] = {}
    retired_discounts: set[int] = set()
    month_customers: dict[tuple[int, str], set[int]] = {}
    month_assets: dict[tuple[int, str], set[int]] = {}
    scope_assets_by_month = month_seen_sets(blank)
    scope_customers_by_month = month_seen_sets(blank)
    unattributed = blank_month_cells(blank, discount_blank_month)
    stray_customers = month_seen_sets(blank)
    outside = dict.fromkeys(DISCOUNT_SUM_KEYS, 0)
    window = dict.fromkeys(DISCOUNT_SUM_KEYS, 0)
    for reservation in store.fetch_all(
        """
        SELECT id, customer_id, starts_at, ends_at, quoted_cents,
               substr(created_at, 1, 7) AS month
        FROM reservations
        WHERE created_at >= ? AND created_at < ? ORDER BY id
        """,
        (start_text, end_text),
    ):
        reservation_id = int(reservation["id"])
        month, quoted = str(reservation["month"]), int(reservation["quoted_cents"])
        customer_id = int(reservation["customer_id"])
        days = billable_days(
            parse_instant(str(reservation["starts_at"]), field="starts_at"),
            parse_instant(str(reservation["ends_at"]), field="ends_at"),
            grace=GRACE,
        )
        window_reservations.add(reservation_id)
        lines = lines_by_reservation.get(reservation_id, [])
        if not lines:
            discount_add_share(window, 0, quoted, 0)
            discount_add_share(unattributed[month], 0, quoted, 0)
            stray_customers[month].add(customer_id)
            continue
        for part, (asset_id, group_id, cross_code, status, rate) in split_parts(quoted, lines):
            list_cents = rate * days
            discount_add_share(window, list_cents, part, days)
            if cross_filter is not None and cross_code != cross_filter:
                discount_add_share(outside, list_cents, part, days)
                continue
            bucket = monthly.setdefault((group_id, month), discount_blank_month(blank[month]))
            band = discount_add_share(bucket, list_cents, part, days)
            group_bands = bands.setdefault(group_id, dict.fromkeys(DISCOUNT_BANDS, 0))
            group_bands[band] += 1
            if (
                scope == "category"
                and status in ("retired", "lost")
                and band in ("shallow", "standard", "deep", "extreme")
            ):
                retired_discounts.add(group_id)
            group_reservations.setdefault(group_id, set()).add(reservation_id)
            group_assets.setdefault(group_id, set()).add(asset_id)
            month_customers.setdefault((group_id, month), set()).add(customer_id)
            month_assets.setdefault((group_id, month), set()).add(asset_id)
            scope_reservations_by_month[month].add(reservation_id)
            scope_assets_by_month[month].add(asset_id)
            scope_customers_by_month[month].add(customer_id)
    finish_seen_counts(monthly, {"customer_count": month_customers, "asset_count": month_assets})
    finish_seen_counts(unattributed, {"customer_count": stray_customers})
    data: dict[str, Any] = dict(
        monthly=monthly,
        bands=bands,
        **{f"{scope}_reservations": group_reservations, f"{scope}_assets": group_assets},
    )
    if scope == "category":
        data["retired_discounts"] = retired_discounts
    data.update(
        scope_reservations_by_month=scope_reservations_by_month,
        scope_assets_by_month=scope_assets_by_month,
        scope_customers_by_month=scope_customers_by_month,
        unattributed=unattributed,
        outside=outside,
        window=window,
        window_reservation_count=len(window_reservations),
    )
    return data


@dataclass(frozen=True)
class DepositSpec:
    """One deposit report definition: metric, scope, attribution."""

    scope: str
    attribution: str
    shape: str
    metric: str = "deposit"


_kit_reasons = _reasons_fn(
    (
        "custody_taken_growing",
        "custody_taken_declining",
        "deposit_checkout_count",
        "no_deposits_taken",
    ),
    lambda e: (int(e["refunded_cents"]) > int(e["taken_cents"]), "refunds_exceed_taken"),
    lambda e: (int(e["taken_cents"]) < int(e["required_cents"]), "under_held"),
    lambda e: (int(e["closing_custody_cents"]) < 0, "over_refunded"),
    lambda e: (int(e["closing_custody_cents"]) > 0, "custody_still_held"),
    lambda e: (
        bool(e["deposit_checkout_count"] or e["refund_count"]) and not e["whole_event_count"],
        "never_whole",
    ),
    lambda e: (bool(e["empty"]), "empty"),
    lambda e: (bool(e["unrentable_components"]), "unrentable_component"),
)


def _custody_reasons(spec: DepositSpec, entry: Mapping[str, Any]) -> list[str]:
    if spec.scope == "kit":
        return _kit_reasons(entry)
    return _asset_reasons(entry)


def finish_custody(
    spec: DepositSpec,
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
) -> int:
    """Decorate custody entries (asset/kit) and the fleet months.

    Returns the scope opening custody. A kit's share is of attributed
    taken (its shares overlap between kits); an asset's is of scope
    taken. Key order is the reports' historical order.
    """
    kit = spec.scope == "kit"
    scope_taken = [int(fleet["taken_cents"]) for fleet in fleet_months]
    total_taken = sum(scope_taken)
    scope_opening = sum(int(entry["opening_custody_cents"]) for entry in entries)
    share_key = "share_of_attributed_taken_percent" if kit else "share_of_scope_taken_percent"
    for entry in entries:
        _custody_decorate(entry["months"], int(entry["opening_custody_cents"]), scope_taken)
        if kit:
            for month in entry["months"]:
                month[share_key] = month.pop("share_of_scope_taken_percent")
        entry.update(_custody_trend(entry["months"]))
        taken, required = int(entry["taken_cents"]), int(entry["required_cents"])
        entry["closing_custody_cents"] = int(entry["opening_custody_cents"]) + int(
            entry["net_custody_cents"]
        )
        entry[share_key] = _percent(taken, total_taken)
        entry["refund_rate_percent"] = _percent(int(entry["refunded_cents"]), taken)
        entry["coverage_percent"] = _percent(taken, required)
        entry["shortfall_cents"] = required - taken
        checkouts = int(entry["deposit_checkout_count"])
        entry["taken_per_deposit_checkout_cents"] = _per_unit(taken, checkouts)
        if kit:
            entry["taken_per_component_cents"] = _per_unit(taken, int(entry["components"]))
        entry["reasons"] = _custody_reasons(spec, entry)
    _custody_decorate(fleet_months, scope_opening, None)
    return scope_opening


def closing_totals(totals: dict[str, Any], prefixes: tuple[str, ...]) -> None:
    """Closing custody beside each opening/net pair, in place."""
    for prefix in prefixes:
        totals[f"{prefix}closing_custody_cents"] = (
            totals[f"{prefix}opening_custody_cents"] + totals[f"{prefix}net_custody_cents"]
        )


def _movement_entry_reasons(spec: DepositSpec, entry: Mapping[str, Any]) -> list[str]:
    if spec.scope == "category":
        return _movement_reasons(
            entry,
            (bool(entry["retired_asset_deposit"]), "retired_asset_deposits"),
            (not entry["registered_asset_count"], "empty_category"),
        )
    return _depot_reasons(entry)


def finish_movement(
    spec: DepositSpec,
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
    data: dict[str, Any],
    segments: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Decorate, rank and total movement entries (category/depot)."""
    scope_taken = [int(fleet["taken_cents"]) for fleet in fleet_months]
    total_taken = sum(scope_taken)
    for entry in entries:
        _movement_decorate(entry["months"], scope_taken)
        entry.update(_movement_trend(entry["months"]))
        taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
        net, rentals = int(entry["net_movement_cents"]), int(entry["rental_count"])
        entry["share_of_scope_taken_percent"] = _percent(taken, total_taken)
        entry["refund_rate_percent"] = _percent(refunded, taken)
        entry["taken_per_rental_cents"] = _per_unit(taken, rentals)
        entry["net_per_rental_cents"] = _per_unit(net, rentals)
        deposits = int(entry["deposit_count"])
        entry["refunds_per_deposit"] = _per_unit(int(entry["refund_count"]), deposits)
        entry["reasons"] = _movement_entry_reasons(spec, entry)
    _movement_decorate(fleet_months, None)
    code_key = f"{spec.scope}_code"
    ranked = _rank_entries(
        entries,
        key=lambda e: (-int(e["taken_cents"]), -int(e["net_movement_cents"]), e[code_key]),
    )
    totals = dict(
        **_totals_head(
            spec.scope,
            entries,
            segments,
            "deposit_count",
            "refund_count",
            ranked=ranked,
            top_key="taken_cents",
        ),
        **_totals_sums(
            fleet_months,
            _MOVEMENT_SUM_KEYS,
            prefixes=("unattributed",),
            outside=data["outside"],
            window=data["window"],
        ),
        window_rental_count=data["window_rental_count"],
        window_deposit_rental_count=data["window_deposit_rental_count"],
        window_refund_payment_count=data["window_refund_payment_count"],
        ordinary_refund_count=data["ordinary_refund_count"],
        ordinary_refund_cents=data["ordinary_refund_cents"],
        direction_counts=_direction_counts(entries),
    )
    return ranked, totals


def finish_customer(
    spec: DepositSpec,
    entries: list[dict[str, Any]],
    fleet_months: list[dict[str, Any]],
) -> tuple[list[int], int]:
    """Decorate customer entries/fleet; return (closings, opening)."""
    del spec  # one customer shape; the spec states it for the record
    fleet_opening = sum(int(entry["opening_cents"]) for entry in entries)
    _customer_decorate(fleet_months, fleet_opening, None)
    scope_closings = [int(fleet["closing_cents"]) for fleet in fleet_months]
    for entry in entries:
        _customer_decorate(entry["months"], int(entry["opening_cents"]), scope_closings)
        entry["closing_cents"] = int(entry["months"][-1]["closing_cents"])
        entry.update(_customer_trend(entry["months"]))
        taken, refunded = int(entry["taken_cents"]), int(entry["refunded_cents"])
        entry["share_of_scope_closing_percent"] = _percent(
            int(entry["closing_cents"]), scope_closings[-1]
        )
        entry["refund_rate_percent"] = _percent(refunded, taken)
        entry["return_rate_percent"] = _percent(refunded, int(entry["opening_cents"]) + taken)
        entry["average_taken_cents"] = (
            _rounded(Fraction(taken, int(entry["taken_count"]))) if entry["taken_count"] else None
        )
        entry["average_refund_cents"] = (
            _rounded(Fraction(refunded, int(entry["refund_count"])))
            if entry["refund_count"]
            else None
        )
        stock_remaining = int(entry["awaiting_refund_cents"]) + int(entry["still_out_cents"])
        entry["stock_remaining_cents"] = stock_remaining
        entry["custody_difference_cents"] = int(entry["closing_cents"]) - stock_remaining
        entry["reasons"] = _customer_reasons(entry)
    return scope_closings, fleet_opening
