"""Printable plain-text labels, packing lists and handover sheets.

These documents are meant for a depot printer or a clipboard, so the
layout is fixed-width, deterministic and free of terminal escapes: the
same database state always renders byte-for-byte the same sheet. Long
names wrap inside the requested width instead of pushing columns out of
alignment, and control characters in stored text are flattened so a
stray newline in a name cannot break the box.

Nothing here writes. Unknown assets, depots, kits and rentals are
refused with the same typed errors the rest of Kitward raises, and an
empty label sheet is refused rather than printed blank. A stored value
of the wrong type (only reachable by writing the database directly) is
refused typed too, rather than printed as a Python repr or silently
truncated into a plausible-looking figure.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from kitward import registry
from kitward.asset_report_support import asset_row
from kitward.errors import NotFoundError, ValidationError
from kitward.labels_sheets import kit_packing_list, rental_handover_sheet
from kitward.labels_support import MIN_LABEL_WIDTH as _MIN_LABEL_WIDTH
from kitward.labels_support import checked_width as _checked_width
from kitward.labels_support import clean as _clean
from kitward.labels_support import field as _field
from kitward.labels_support import stored_int as _stored_int
from kitward.labels_support import stored_text as _stored_text
from kitward.labels_support import wrap as _wrap
from kitward.money import format_money
from kitward.store import Store
from kitward.validation import require_code, require_int

__all__ = [
    "asset_label",
    "kit_packing_list",
    "label_sheet",
    "rental_handover_sheet",
]

_ASSET_SELECT = (
    "SELECT assets.*, categories.code AS category_code, "
    "categories.name AS category_name, depots.code AS depot_code, "
    "depots.name AS depot_name "
    "FROM assets "
    "JOIN categories ON categories.id = assets.category_id "
    "JOIN depots ON depots.id = assets.depot_id"
)


def _asset_row(store: Store, code: str) -> dict[str, Any]:
    return asset_row(store, code, _ASSET_SELECT + " WHERE assets.code = ?", field="asset code")


def _render_label(asset: dict[str, Any], width: int) -> str:
    inner = width - 4
    border = "+" + "-" * (width - 2) + "+"
    code = _stored_text(asset["code"], "asset code")
    # The code is the one thing read across a yard, so it gets the whole
    # top of the label, letter-spaced when that fits.
    spaced = " ".join(code)
    headline = spaced if len(spaced) <= inner else code
    lines = [border]
    for chunk in _wrap(headline, inner):
        lines.append(f"| {chunk.center(inner)} |")
    lines.append(border)
    body: list[str] = []
    body.extend(_wrap(_clean(asset["name"], "asset name"), inner))
    category = _stored_text(asset["category_code"], "category code")
    body.extend(
        _field(
            "Category:", f"{category} ({_clean(asset['category_name'], 'category name')})", inner
        )
    )
    depot = _stored_text(asset["depot_code"], "depot code")
    body.extend(_field("Depot:", f"{depot} ({_clean(asset['depot_name'], 'depot name')})", inner))
    rate = _stored_int(asset["daily_rate_cents"], "daily rate")
    body.extend(_field("Rate:", f"{format_money(rate)}/day", inner))
    deposit = _stored_int(asset["deposit_cents"], "deposit")
    body.extend(_field("Deposit:", format_money(deposit), inner))
    body.extend(_field("Status:", _stored_text(asset["status"], "asset status"), inner))
    meter = _stored_int(asset["meter_hours"], "meter hours")
    body.extend(_field("Meter:", f"{meter}h", inner))
    stored_serial = asset.get("serial")
    serial = "" if stored_serial is None else _clean(stored_serial, "serial")
    if serial:
        body.extend(_field("Serial:", serial, inner))
    lines.extend(f"| {line:<{inner}} |" for line in body)
    lines.append(border)
    return "\n".join(lines)


def asset_label(store: Store, asset_code: str, width: int = 42) -> str:
    """One boxed asset label, ``width`` characters wide, newline-terminated.

    The asset code headlines the label; name, category, depot, daily
    rate, deposit, status and meter reading follow, with the serial
    number when one is recorded. Widths from 30 to 120 are accepted.
    """
    checked = _checked_width(width, minimum=_MIN_LABEL_WIDTH)
    return _render_label(_asset_row(store, asset_code), checked) + "\n"


def _sheet_assets(
    store: Store,
    asset_codes: Sequence[str] | None,
    depot_code: str | None,
) -> list[dict[str, Any]]:
    depot = registry.get_depot(store, depot_code) if depot_code is not None else None
    if asset_codes is None:
        if depot is None:
            rows = store.fetch_all(_ASSET_SELECT + " ORDER BY assets.code")
        else:
            rows = store.fetch_all(
                _ASSET_SELECT + " WHERE assets.depot_id = ? ORDER BY assets.code",
                (depot["id"],),
            )
    else:
        if isinstance(asset_codes, str) or not isinstance(asset_codes, (list, tuple)):
            raise ValidationError(
                "asset codes must be a list of asset codes", code="bad_asset_codes"
            )
        cleaned = [require_code(code, field="asset code") for code in asset_codes]
        if len(set(cleaned)) != len(cleaned):
            raise ValidationError(
                "a label sheet cannot contain the same asset twice", code="duplicate_asset"
            )
        if not cleaned:
            raise ValidationError("no assets selected for labels", code="empty_selection")
        placeholders = ", ".join("?" for _ in cleaned)
        found = store.fetch_all(
            _ASSET_SELECT + f" WHERE assets.code IN ({placeholders})",
            tuple(cleaned),
        )
        by_code = {_stored_text(row["code"], "asset code"): row for row in found}
        rows = []
        for code in cleaned:
            row = by_code.get(code)
            if row is None:
                raise NotFoundError(f"no asset with code {code!r}", code="asset_not_found")
            if depot is not None and row["depot_id"] != depot["id"]:
                at_depot = _stored_text(row["depot_code"], "depot code")
                raise ValidationError(
                    f"asset {code!r} is at depot {at_depot!r}, not {depot['code']!r}",
                    code="asset_not_at_depot",
                )
            rows.append(row)
    if not rows:
        raise ValidationError("no assets selected for labels", code="empty_selection")
    return rows


def label_sheet(
    store: Store,
    asset_codes: Sequence[str] | None = None,
    depot_code: str | None = None,
    *,
    labels_per_page: int = 6,
    width: int = 42,
) -> str:
    """A paginated sheet of asset labels, ready to print and cut.

    With no selection every asset is labelled in code order; a depot
    code narrows that to one depot. Explicit ``asset_codes`` keep the
    caller's order, and combined with a depot code every named asset
    must live there. Pages carry a ``Page n of m`` header and are
    separated by a form feed, ``labels_per_page`` labels to a page.
    """
    checked_width = _checked_width(width, minimum=_MIN_LABEL_WIDTH)
    per_page = require_int(labels_per_page, field="labels per page", minimum=1, maximum=100)
    assets = _sheet_assets(store, asset_codes, depot_code)
    labels = [_render_label(asset, checked_width) for asset in assets]
    pages = [labels[start : start + per_page] for start in range(0, len(labels), per_page)]
    rendered = [
        f"Page {number} of {len(pages)}\n\n" + "\n\n".join(page)
        for number, page in enumerate(pages, start=1)
    ]
    return "\n\f\n".join(rendered) + "\n"
