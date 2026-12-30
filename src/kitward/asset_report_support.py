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
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Any

from kitward import markers
from kitward.errors import NotFoundError, ValidationError
from kitward.ledger_rows import CHARGE_KINDS as CHARGE_KINDS
from kitward.store import Store, coded_row, registered_code
from kitward.timeparse import format_instant
from kitward.trend_support import grouped_rows
from kitward.trend_support import merged_seconds as merged_seconds
from kitward.validation import bounded_check, require_code

DAY_SECONDS = 86_400
WEEK = timedelta(days=7)
UNATTRIBUTED = "unattributed"
MAX_LIFE_YEARS = 50
RENTABLE = ("available", "maintenance")

# A charge split across its reservation lines, remainder to the
# first asset code: the CTE naming each line's position and the
# per-line share expression over it, shared by the revenue reads.
LINE_POSITIONS_CTE = """
        WITH line_positions AS (
            SELECT rl.reservation_id AS reservation_id,
                   rl.asset_id AS asset_id,
                   COUNT(*) OVER (PARTITION BY rl.reservation_id) AS line_count,
                   ROW_NUMBER() OVER (
                       PARTITION BY rl.reservation_id ORDER BY a.code
                   ) AS position
            FROM reservation_lines rl
            JOIN assets a ON a.id = rl.asset_id
        )
        """

CHARGE_SHARE_SQL = """c.amount_cents / lp.line_count
                   + CASE WHEN lp.position = 1
                          THEN c.amount_cents
                               - (c.amount_cents / lp.line_count) * lp.line_count
                          ELSE 0 END"""
BOOKING_STATUSES = ("draft", "confirmed", "fulfilled", "cancelled", "expired")


def age_bucket(age_days: int | None) -> str:
    """Age in days as a fixed bucket label; unknown age stays named."""
    if age_days is None:
        return "unknown"
    if age_days <= 7:
        return "days_0_7"
    if age_days <= 30:
        return "days_8_30"
    if age_days <= 60:
        return "days_31_60"
    if age_days <= 90:
        return "days_61_90"
    return "days_over_90"


def selected_rows(
    rows: list[dict[str, Any]], code: str | None, label: str, field: str | None = None
) -> list[dict[str, Any]]:
    """Rows for one code, or all rows; an unknown code refuses by name."""
    if code is None:
        return rows
    wanted = require_code(code, field=field or f"{label}_code")
    chosen = [row for row in rows if row["code"] == wanted]
    if not chosen:
        raise NotFoundError(f"no {label} with code {wanted!r}", code=f"{label}_not_found")
    return chosen


def asset_row(store: Store, code: str, select: str, *, field: str = "asset_code") -> dict[str, Any]:
    """One asset row by code, refused by name when not registered."""
    return coded_row(store, select, code, field=field, noun="asset")


def registered_filter(store: Store, table: str, code: str | None, *, field: str) -> str | None:
    """A depot/category filter code, refused when not registered.

    ``None`` means no filter. ``table`` is a fixed name chosen by the
    calling report, never caller input; the code is bound.
    """
    return None if code is None else registered_code(store, table, code, field=field)


def asset_head(row: dict[str, Any], in_service: datetime) -> dict[str, Any]:
    """The identity head every per-asset entry starts with, in order."""
    return {
        "asset_code": row["code"],
        "name": row["name"],
        "depot_code": row["depot_code"],
        "category_code": row["category_code"],
        "status": row["status"],
        "in_service_at": format_instant(in_service),
    }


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
    return int(asset_row(store, asset_code, "SELECT id FROM assets WHERE code = ?")["id"])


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


checked_int = bounded_check("{field} must be a whole number from {low} to {high}", default_low=1)


def checked_moment(value: datetime | str, *, field: str) -> datetime:
    result = markers.checked_moment(
        value,
        field=field,
        naive_message=f"{field} must carry a UTC offset",
        naive_mode="tzinfo",
    )
    assert result is not None  # a required instant never defaults
    return result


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
    return grouped_rows(rows, "asset_id")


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


def single_asset_entry(
    store: Store,
    asset_code: str,
    report: Callable[[str], dict[str, Any]],
    header_keys: tuple[str, ...],
    *,
    missing_template: str,
    check_registered: bool = True,
) -> dict[str, Any]:
    """One asset's entry from its fleet report, code checked first.

    ``report`` builds the fleet report for the cleaned code;
    ``missing_template`` is the absent-entry refusal with ``{code}``
    and ``{ends_at}`` filled from the report.
    """
    code = require_code(asset_code, field="asset_code")
    built = report(code)
    return report_asset_entry(
        store,
        built,
        code,
        header_keys,
        missing_message=missing_template.format(code=repr(code), ends_at=built["ends_at"]),
        check_registered=check_registered,
    )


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


EXCLUDED_ASSET_STATUSES = ("retired", "lost")


def window_asset_entries(
    rows: list[dict[str, Any]],
    end: datetime,
    include_excluded_statuses: bool,
    entry_fn: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[list[dict[str, Any]], int, int]:
    """Entries for assets in service before ``end``, exclusions counted.

    Assets registered at or after ``end`` are not in service for the
    window; retired/lost assets leave the fleet report unless the
    single-asset call asks to include them.
    """
    from kitward.timeparse import parse_instant

    entries: list[dict[str, Any]] = []
    excluded_assets = 0
    excluded_not_in_service = 0
    for row in rows:
        if parse_instant(str(row["created_at"]), field="created_at") >= end:
            excluded_not_in_service += 1
            continue
        if not include_excluded_statuses and row["status"] in EXCLUDED_ASSET_STATUSES:
            excluded_assets += 1
            continue
        entries.append(entry_fn(row))
    return entries, excluded_assets, excluded_not_in_service


def band_counts(entries: list[dict[str, Any]], bands: tuple[str, ...]) -> dict[str, int]:
    """Entry count per band, every band present in band order."""
    counts = {band: 0 for band in bands}
    for entry in entries:
        counts[str(entry["band"])] += 1
    return counts


def window_report_envelope(
    start: datetime,
    end: datetime,
    assets: list[dict[str, Any]],
    totals: dict[str, Any],
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The shared window-report envelope, extras after the totals."""
    return {
        "starts_at": format_instant(start),
        "ends_at": format_instant(end),
        "window_seconds": int((end - start).total_seconds()),
        "assets": assets,
        "totals": totals,
        **(extras or {}),
    }


def single_window_asset(
    store: Store,
    asset_code: str,
    report_fn: Callable[[str], dict[str, Any]],
) -> dict[str, Any]:
    """One asset's window entry; retired/lost still answer, unborn refuse."""
    code = require_code(asset_code, field="asset_code")
    report = report_fn(code)
    return report_asset_entry(
        store,
        report,
        code,
        ("starts_at", "ends_at"),
        missing_message=f"asset {code!r} entered service at or after {report['ends_at']}",
        check_registered=False,
    )
