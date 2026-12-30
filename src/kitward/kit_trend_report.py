"""One kit money trend report shape, bound by a small spec.

The kit balance, charge, deposit, discount, insurance, payment and
warranty trends all open the same way -- window checks, kit filter,
kit register and components, cohort aggregates, one entry per kit,
fleet months -- and close with the same envelope. The invoice and
tax trends share the taxed shape below them. Each report supplies
only what differs: how its cohort loads, how one entry is shaped,
and how entries are decorated, ranked and totalled. Refusal order
is the reports' own: the window first, then the kit filter's shape
inside it, then the register and the unknown-kit refusal, then the
cohort; the taxed reports refuse a bad tax before the row cap.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from kitward.asset_charge_trend import _checked_moment
from kitward.asset_invoice_trend import _checked_tax
from kitward.asset_revenue_trend import _checked_limit, _month_segments
from kitward.scoped_trend_support import checked_kit_components as _checked_kit_components
from kitward.scoped_trend_support import entity_month_rows as _entity_month_rows
from kitward.scoped_trend_support import ordered_window as _ordered_window
from kitward.scoped_trend_support import report_window as _report_window
from kitward.scoped_trend_support import scoped_fleet_months_fn as _scoped_fleet_months_fn
from kitward.scoped_trend_support import scoped_money_rows_fn as _scoped_money_rows_fn
from kitward.scoped_trend_support import scoped_report as _scoped_report
from kitward.scoped_trend_support import scoped_single_fn as _scoped_single_fn
from kitward.scoped_trend_support import trend_report as _trend_report
from kitward.store import Store
from kitward.timeparse import format_instant
from kitward.trend_support import CohortWindow as _CohortWindow
from kitward.trend_support import Instant as Instant
from kitward.trend_support import checked_window as _checked_window
from kitward.trend_support import require_window_cap
from kitward.validation import require_code

KitRow = Mapping[str, Any]
MonthRows = list[dict[str, Any]]
TrendData = dict[str, Any]
KitComponents = dict[int, Any]

# (store, window, kits, components, kits of asset) -> (cohort data, extra)
Load = Callable[..., tuple[dict[str, Any], Any]]
# (kit row, kit id, months, cohort data, components, extra) -> entry
Entry = Callable[
    [Mapping[str, Any], Any, list[dict[str, Any]], dict[str, Any], dict[int, Any], Any],
    dict[str, Any],
]
# (entries, fleet months, cohort data, segments, extra) -> (ranked, totals)
Finish = Callable[
    [list[dict[str, Any]], list[dict[str, Any]], dict[str, Any], list[dict[str, Any]], Any],
    tuple[list[dict[str, Any]], dict[str, Any]],
]
# (kits, cohort data, segments, blank month, defaults) -> (kit, kit id, months) rows
Months = Callable[..., Any]


def _entries(
    kits: Any,
    data: dict[str, Any],
    segments: Any,
    blank_month: Callable[..., dict[str, Any]],
    defaults: tuple[str, ...],
    months_fn: Months | None,
    entry: Entry,
    components: dict[int, Any],
    extra: Any,
) -> list[dict[str, Any]]:
    rows = (
        months_fn(kits, data, segments, blank_month, defaults)
        if months_fn is not None
        else _entity_month_rows(kits, data, segments, blank_month, defaults)
    )
    return [entry(kit, kit_id, months, data, components, extra) for kit, kit_id, months in rows]


def kit_trend_report_fn(
    name: str,
    doc: str,
    blank_month: Callable[..., dict[str, Any]],
    sum_keys: tuple[str, ...],
    count_keys: tuple[str, ...],
    entry: Entry,
    finish: Finish,
    rows_key: str = "",
    *,
    fleet_kwargs: Mapping[str, Any] | None = None,
    aggregates: Callable[..., dict[str, Any]] | None = None,
    load: Load | None = None,
    defaults: tuple[str, ...] = (),
    months_fn: Months | None = None,
    rows_fn: Callable[..., Any] | None = None,
    beside: str = "beside",
    checked_moment: bool = True,
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one kit money trend report, its single reader and its rows.

    ``beside`` names where the fleet filler reads its beside sums:
    the cohort's ``beside`` mapping, or the cohort itself. The
    payment trend checks its instants without the fractional-second
    refusal the others share, so ``checked_moment`` stays its own.
    """
    fleet_months_fn = _scoped_fleet_months_fn(
        blank_month, sum_keys, "kit", count_keys, **(fleet_kwargs or {})
    )
    if load is None:
        assert aggregates is not None

        def load(
            store: Store, win: Any, _kits: Any, components: Any, kits_of_asset: Any
        ) -> tuple[dict[str, Any], None]:
            return aggregates(
                store, _CohortWindow(win[4], win[5], win[6]), components, kits_of_asset
            ), None

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        kit_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        if checked_moment:
            win = _report_window(
                starts_at, ends_at, limit, kit_code, field="kit_code", moment_fn=_checked_moment
            )
        else:
            win = _report_window(starts_at, ends_at, limit, kit_code, field="kit_code")
        wanted, segments = win[3], win[6]
        kits, components, kits_of_asset = _checked_kit_components(store, wanted)
        data, extra = load(store, win, kits, components, kits_of_asset)
        entries = _entries(
            kits, data, segments, blank_month, defaults, months_fn, entry, components, extra
        )
        fleet_months = fleet_months_fn(
            entries, data, segments, beside=data["beside"] if beside == "beside" else data
        )
        ranked, totals = finish(entries, fleet_months, data, segments, extra)
        return _trend_report(ranked, "kit", win, fleet_months, totals, head=dict(kit_code=wanted))

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    single = _scoped_single_fn(report, "kit", "kit_code")
    rows = rows_fn if rows_fn is not None else _scoped_money_rows_fn("kit", rows_key, name)
    return report, single, rows


def kit_tax_trend_report_fn(
    name: str,
    doc: str,
    blank_month: Callable[..., dict[str, Any]],
    sum_keys: tuple[str, ...],
    count_keys: tuple[str, ...],
    aggregates: Callable[..., dict[str, Any]],
    entry: Entry,
    finish: Finish,
    rows_key: str,
    *,
    fleet_kwargs: Mapping[str, Any] | None = None,
    defaults: tuple[str, ...] = (),
    checked_window: bool,
) -> tuple[Callable[..., dict[str, Any]], Callable[..., dict[str, Any]], Callable[..., Any]]:
    """Bind one taxed kit trend report (invoice, tax), single and rows.

    Tax is refused before the row cap in both: the window first with
    no cap, then tax, then the cap, then the kit filter's shape.
    ``checked_window`` keeps each report's own window check.
    """
    fleet_months_fn = _scoped_fleet_months_fn(
        blank_month, sum_keys, "kit", count_keys, **(fleet_kwargs or {})
    )

    def report(
        store: Store,
        starts_at: Instant,
        ends_at: Instant,
        *,
        tax_percent: int = 0,
        kit_code: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        if checked_window:
            start, end, _ = _checked_window(starts_at, ends_at, None, moment_fn=_checked_moment)
        else:
            start, end = _ordered_window(starts_at, ends_at, _checked_moment)
            require_window_cap(start, end)
        checked_tax = _checked_tax(tax_percent)
        checked_limit = _checked_limit(limit)
        wanted = None if kit_code is None else require_code(kit_code, field="kit_code")
        start_text, end_text = format_instant(start), format_instant(end)
        segments = _month_segments(start, end)
        kits, components, kits_of_asset = _checked_kit_components(store, wanted)
        data = aggregates(
            store,
            _CohortWindow(start_text, end_text, segments),
            components,
            kits_of_asset,
            checked_tax,
        )
        entries = _entries(
            kits, data, segments, blank_month, defaults, None, entry, components, checked_tax
        )
        fleet_months = fleet_months_fn(entries, data, segments, beside=data["beside"])
        ranked, totals = finish(entries, fleet_months, data, segments, checked_tax)
        return _scoped_report(
            ranked,
            code_key="kit_code",
            wanted=wanted,
            limit=checked_limit,
            window=(start_text, end_text),
            months=(segments, fleet_months),
            totals=totals,
            head=dict(tax_percent=checked_tax, kit_code=wanted),
        )

    report.__name__ = name
    report.__qualname__ = name
    report.__doc__ = doc
    single = _scoped_single_fn(report, "kit", "kit_code", extra_keys=("tax_percent",))
    rows = _scoped_money_rows_fn("kit", rows_key, name)
    return report, single, rows


def decorate_entries(
    entries: MonthRows,
    fleet_months: MonthRows,
    decorate: Callable[..., Any],
    trend: Callable[..., dict[str, Any]],
    attributed: list[int],
    share: str | None,
    reasons: Callable[[Mapping[str, Any]], list[str]],
    fill: Callable[[dict[str, Any]], None],
    rates: Callable[[Mapping[str, Any]], dict[str, Any]] | None = None,
) -> None:
    """Decorate each entry's months, rename its share, trend, fill, flag.

    The fleet months are decorated last with no attribution, as
    every kit money trend already did.
    """
    for entry in entries:
        decorate(entry["months"], attributed)
        if share is not None:
            for month in entry["months"]:
                month[f"share_of_attributed_{share}_percent"] = month.pop(
                    f"share_of_scope_{share}_percent"
                )
        if rates is None:
            entry.update(trend(entry["months"]))
        else:
            entry.update(trend(entry["months"]), **rates(entry))
        fill(entry)
        entry["reasons"] = reasons(entry)
    decorate(fleet_months, None)
