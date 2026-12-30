"""Shared building blocks for the per-asset reports.

The asset reports each own their rules, windows and scoring. What
they genuinely share lives here once: registered depot/category
filters, bounded whole-number checks, overlap-free interval seconds,
two-decimal presentation, score bands, extracting one asset's entry
from a fleet report, and projecting report entries to flat rows.
Error wording, error codes and key order match the reports that
used these pieces before they were gathered here.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.store import Store
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.validation import require_code


def asset_row(store: Store, code: str, select: str, *, field: str = "asset_code") -> dict[str, Any]:
    """One asset row by code, refused by name when not registered."""
    cleaned = require_code(code, field=field)
    row = store.fetch_one(select, (cleaned,))
    if row is None:
        raise NotFoundError(f"no asset with code {cleaned!r}", code="asset_not_found")
    return row


def registered_filter(store: Store, table: str, code: str | None, *, field: str) -> str | None:
    """A depot/category filter code, refused when not registered.

    ``None`` means no filter. ``table`` is a fixed name chosen by the
    calling report, never caller input; the code is bound.
    """
    if code is None:
        return None
    cleaned = require_code(code, field=field)
    found = store.fetch_one(f"SELECT code FROM {table} WHERE code = ?", (cleaned,))  # noqa: S608
    if found is None:
        noun = field.removesuffix("_code")
        raise NotFoundError(f"no {noun} with code {cleaned!r}", code=f"{noun}_not_found")
    return cleaned


def require_registered(store: Store, table: str, code: str, *, field: str) -> str:
    """A required depot/category code, refused when not registered."""
    cleaned = registered_filter(store, table, code, field=field)
    assert cleaned is not None  # code was required, never None
    return cleaned


def depot_filter(store: Store, depot_code: str | None) -> str | None:
    """The named depot, refused by name when it is not registered."""
    return registered_filter(store, "depots", depot_code, field="depot_code")


def asset_id(store: Store, asset_code: str) -> int:
    """The registered asset's id, refused by name when unknown."""
    code = require_code(asset_code, field="asset_code")
    row = store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,))
    if row is None:
        raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    return int(row["id"])


def category_codes(store: Store, selected: list[dict[str, Any]]) -> dict[int, str]:
    """Category code per selected asset id, in one set-based query."""
    asset_ids = json.dumps([int(asset["id"]) for asset in selected])
    rows = store.fetch_all(
        "SELECT a.id AS id, c.code AS category_code FROM assets AS a "
        "JOIN categories AS c ON c.id = a.category_id "
        "WHERE a.id IN (SELECT value FROM json_each(?))",
        (asset_ids,),
    )
    return {int(row["id"]): str(row["category_code"]) for row in rows}


def scoped_assets(
    store: Store,
    columns: str,
    depot: str | None = None,
    category: str | None = None,
    asset: str | None = None,
) -> list[dict[str, Any]]:
    """Register rows in asset/depot/category scope, by asset code.

    ``columns`` is the caller's literal select list (asset columns
    aliased ``a.``, depot/category codes as ``d.``/``c.``), never
    caller input; the filter codes are bound, ``None`` unfiltered.
    """
    return store.fetch_all(
        f"SELECT {columns} FROM assets a "  # noqa: S608
        "JOIN depots d ON d.id = a.depot_id "
        "JOIN categories c ON c.id = a.category_id "
        "WHERE (? IS NULL OR a.code = ?) AND (? IS NULL OR d.code = ?) "
        "AND (? IS NULL OR c.code = ?) ORDER BY a.code",
        (asset, asset, depot, depot, category, category),
    )


def checked_int(value: int, *, field: str, maximum: int, minimum: int = 1) -> int:
    # Hand-checked so an absurd digit count is refused without ever
    # rendering the offending value into the error message.
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValidationError(
            f"{field} must be a whole number from {minimum} to {maximum}", code="bad_int"
        )
    return value


def checked_moment(value: datetime | str, *, field: str) -> datetime:
    if isinstance(value, str) and "." in value:
        raise ValidationError(f"{field} must not carry fractional seconds", code="bad_time")
    if isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is None:
        # A tzinfo that yields no offset is naive in effect; letting
        # it through would silently read it as local time.
        raise ValidationError(f"{field} must carry a UTC offset", code="bad_time")
    return markers.stored_moment(value, field=field)


evaluation_instant = markers.evaluation_instant_fn("as_of must carry a UTC offset")


def two_decimals(value: Fraction) -> float:
    """An exact rational presented at two decimals, half-up."""
    decimal = Decimal(value.numerator) / Decimal(value.denominator)
    return float(decimal.quantize(Decimal("0.01"), ROUND_HALF_UP))


def score_band(
    score: Fraction | int,
    labels: tuple[str, ...],
    bounds: tuple[int, ...] = (85, 70, 50),
) -> str:
    """First label whose bound the score reaches; last label below all."""
    for bound, label in zip(bounds, labels, strict=False):
        if score >= bound:
            return label
    return labels[-1]


def grouped_by_asset(rows: list[dict[str, Any]]) -> dict[int, list[dict[str, Any]]]:
    """Cohort rows grouped by their ``asset_id``, order preserved."""
    grouped: dict[int, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["asset_id"]), []).append(row)
    return grouped


def report_asset_entry(
    store: Store,
    report: Mapping[str, Any],
    code: str,
    header_keys: tuple[str, ...],
    *,
    missing_message: str,
    check_registered: bool = True,
) -> dict[str, Any]:
    """One asset's entry from a fleet report, header keys first.

    An unknown code is ``asset_not_found`` when the register is
    checked; a registered asset absent from the report (not yet in
    service for its window) refuses with ``missing_message``.
    """
    for entry in report["assets"]:
        if entry["asset_code"] == code:
            return {**{key: report[key] for key in header_keys}, **entry}
    if check_registered:
        exists = store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,))
        if exists is None:
            raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
    raise ValidationError(missing_message, code="bad_time")


def report_asset_entry_fn(
    name: str,
    report_fn: Callable[..., dict[str, Any]],
    header_keys: tuple[str, ...],
    doc: str,
) -> Callable[..., dict[str, Any]]:
    """One asset's entry reader bound to a fleet report function.

    The reader keeps the report's own options and defaults (minus the
    fleet filters), refuses an unknown code by name, and refuses a
    registered asset absent from the report as not yet in service.
    """
    params = [
        param
        for param in inspect.signature(report_fn).parameters.values()
        if param.name not in ("store", "depot_code", "category_code", "limit")
    ]

    def reader(store: Store, asset_code: str, **options: Any) -> dict[str, Any]:
        code = require_code(asset_code, field="asset_code")
        report = report_fn(store, **options)
        return report_asset_entry(
            store,
            report,
            code,
            header_keys,
            missing_message=f"asset {code!r} entered service after {report['as_of']}",
        )

    reader.__name__ = name
    reader.__qualname__ = name
    reader.__doc__ = doc
    reader.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        [
            inspect.Parameter("store", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=Store),
            inspect.Parameter(
                "asset_code", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=str
            ),
            *params,
        ],
        return_annotation=dict[str, Any],
    )
    return reader


def checked_report_assets(
    report: Mapping[str, Any],
    report_name: str,
    required_keys: tuple[str, ...] = ("asset_code",),
) -> list[Mapping[str, Any]]:
    """The asset entries of a report, refusing foreign mappings."""
    assets = report.get("assets") if isinstance(report, Mapping) else None
    if not isinstance(assets, list) or any(
        not isinstance(entry, Mapping) or any(key not in entry for key in required_keys)
        for entry in assets
    ):
        raise ValidationError(f"report is not {report_name}", code="bad_report")
    return assets


def projected_report_rows(
    report: Mapping[str, Any],
    report_name: str,
    keys: str,
    required_keys: tuple[str, ...] = ("asset_code",),
) -> list[dict[str, Any]]:
    """Flat rows holding ``keys`` (space-separated) in that order."""
    fields = keys.split()
    return [
        {field: entry[field] for field in fields}
        for entry in checked_report_assets(report, report_name, required_keys)
    ]


def projected_rows_fn(
    report_name: str,
    keys: str,
    required_keys: tuple[str, ...] = ("asset_code",),
) -> Callable[[Mapping[str, Any]], list[dict[str, Any]]]:
    """One asset report's flat-rows function, with its name and keys."""

    def rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Flat per-asset rows for CSV/table rendering."""
        return projected_report_rows(report, report_name, keys, required_keys)

    return rows
