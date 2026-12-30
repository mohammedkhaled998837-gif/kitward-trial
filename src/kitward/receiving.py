"""Goods receipt: turning delivered purchase-order units into fleet assets.

Receiving is where procurement meets the registry: every unit received
becomes a real asset, ``available`` at the receiving depot in the line's
category, so a receipt names each new asset with its code, daily rate
and deposit. Replacement value defaults to the line's unit cost -- what
was actually paid. The whole receipt is validated before anything is
written, so a refusal creates nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kitward.errors import ConflictError, NotFoundError, StateError, ValidationError
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.procurement import (
    _checked_int,
    _checked_po_id,
    _fields,
    _now,
    _order_dict,
    _order_row,
)
from kitward.store import Store
from kitward.validation import optional_text, require_actor, require_code

_RECEIPT_REQUIRED = ("line_id", "quantity", "asset_codes", "daily_rate_cents", "deposit_cents")
_RECEIPT_FIELDS = (*_RECEIPT_REQUIRED, "replacement_cents", "name")
_MAX_RECEIPTS = 1000


@dataclass(frozen=True)
class _Receipt:
    line_id: int
    quantity: int
    asset_codes: tuple[str, ...]
    daily_rate_cents: int
    deposit_cents: int
    replacement_cents: int | None
    name: str


def _checked_receipts(receipts: Sequence[Mapping[str, Any]]) -> list[_Receipt]:
    if isinstance(receipts, (str, bytes)) or not isinstance(receipts, Sequence) or not receipts:
        raise ValidationError("a receipt needs at least one line", code="empty_receipt")
    if len(receipts) > _MAX_RECEIPTS:
        raise ValidationError(
            f"a receipt may have at most {_MAX_RECEIPTS} lines", code="too_many_receipts"
        )
    checked, seen_lines, seen_codes = [], set(), set()
    for index, raw in enumerate(receipts):
        where = f"receipt {index + 1}"
        record = _fields(raw, _RECEIPT_REQUIRED, _RECEIPT_FIELDS, where)
        line_id = _checked_int(record["line_id"], field="line_id", minimum=1, maximum=2**63 - 1)
        if line_id in seen_lines:
            raise ValidationError(
                f"line {line_id} appears twice in one receipt; combine it into one entry",
                code="duplicate_receipt_line",
            )
        seen_lines.add(line_id)
        quantity = _checked_int(record["quantity"], field="quantity", minimum=1, maximum=100_000)
        raw_codes = record["asset_codes"]
        if isinstance(raw_codes, (str, bytes)) or not isinstance(raw_codes, Sequence):
            raise ValidationError(
                "asset_codes must be a list of asset codes, one per unit received", code="bad_code"
            )
        if len(raw_codes) != quantity:
            raise ValidationError(
                f"{where} receives {quantity} units but names {len(raw_codes)} asset codes; "
                "every unit received becomes a named asset",
                code="asset_code_count",
            )
        codes = tuple(require_code(code, field="asset code") for code in raw_codes)
        for code in codes:
            if code in seen_codes:
                raise ConflictError(
                    f"asset code {code!r} is named twice in this receipt", code="duplicate_code"
                )
            seen_codes.add(code)
        replacement = record.get("replacement_cents")
        checked.append(
            _Receipt(
                line_id=line_id,
                quantity=quantity,
                asset_codes=codes,
                # Storable cap first: require_cents renders the value in its
                # refusal, which crashes on absurd digit counts.
                daily_rate_cents=require_cents(
                    require_storable_cents(record["daily_rate_cents"], field="daily_rate_cents"),
                    field="daily_rate_cents",
                    minimum=0,
                ),
                deposit_cents=require_cents(
                    require_storable_cents(record["deposit_cents"], field="deposit_cents"),
                    field="deposit_cents",
                    minimum=0,
                ),
                replacement_cents=(
                    None
                    if replacement is None
                    else require_cents(
                        require_storable_cents(replacement, field="replacement_cents"),
                        field="replacement_cents",
                        minimum=0,
                    )
                ),
                # Same cap as registry.add_asset: a received asset must
                # not carry a name the registry itself would refuse.
                name=optional_text(record.get("name"), field="name", max_length=200),
            )
        )
    return checked


def receive_purchase_order(
    store: Store,
    actor: str,
    po_id: int,
    receipts: Sequence[Mapping[str, Any]],
    depot_code: str,
) -> dict[str, Any]:
    """Receive goods against a placed order, creating the assets.

    Each receipt maps ``line_id``, ``quantity``, ``asset_codes`` (one new
    code per unit), ``daily_rate_cents`` and ``deposit_cents``;
    ``replacement_cents`` defaults to the line's unit cost and ``name``
    to its description. Assets start ``available`` at ``depot_code``.
    Over-receipt and asset codes already in use are refused, and the
    whole receipt is atomic: a refusal creates nothing. The order becomes
    ``partially_received`` until every line completes, then ``received``;
    the result carries the new codes under ``received_asset_codes``.
    """
    actor = require_actor(actor)
    po_id = _checked_po_id(po_id)
    checked = _checked_receipts(receipts)
    cleaned_depot = require_code(depot_code, field="depot code")
    with store.transaction() as conn:
        order = _order_row(store, po_id)
        if order["status"] not in ("placed", "partially_received"):
            raise StateError(
                f"purchase order {po_id} is {order['status']} and cannot receive goods; "
                "only a placed or partially received order can",
                code="bad_transition",
            )
        depot = store.fetch_one("SELECT * FROM depots WHERE code = ?", (cleaned_depot,))
        if depot is None:
            raise NotFoundError(f"no depot with code {cleaned_depot!r}", code="depot_not_found")
        if not depot["active"]:
            raise StateError(
                f"depot {cleaned_depot!r} is inactive and cannot receive goods",
                code="depot_inactive",
            )
        lines = {
            int(line["id"]): line
            for line in store.fetch_all(
                "SELECT * FROM purchase_order_lines WHERE po_id = ?", (po_id,)
            )
        }
        # Validate the whole receipt before writing anything.
        for receipt in checked:
            line = lines.get(receipt.line_id)
            if line is None:
                raise NotFoundError(
                    f"line {receipt.line_id} is not on purchase order {po_id}",
                    code="line_not_found",
                )
            remaining = int(line["quantity"]) - int(line["received_quantity"])
            if receipt.quantity > remaining:
                raise ConflictError(
                    f"line {receipt.line_id} ordered {line['quantity']} with "
                    f"{line['received_quantity']} already received; receiving "
                    f"{receipt.quantity} more over-receives the order",
                    code="over_receipt",
                )
            for code in receipt.asset_codes:
                if store.fetch_one("SELECT id FROM assets WHERE code = ?", (code,)):
                    raise ConflictError(
                        f"asset code {code!r} is already in use", code="duplicate_code"
                    )
        received_codes: list[str] = []
        for receipt in checked:
            line = lines[receipt.line_id]
            replacement = (
                int(line["unit_cost_cents"])
                if receipt.replacement_cents is None
                else receipt.replacement_cents
            )
            for code in receipt.asset_codes:
                cursor = conn.execute(
                    "INSERT INTO assets(code, name, category_id, depot_id, serial, "
                    "daily_rate_cents, deposit_cents, replacement_cents, meter_hours, "
                    "service_interval_hours, last_service_meter, status, created_at) "
                    "VALUES (?, ?, ?, ?, '', ?, ?, ?, 0, NULL, 0, 'available', ?)",
                    (
                        code,
                        receipt.name or str(line["description"]),
                        line["category_id"],
                        depot["id"],
                        receipt.daily_rate_cents,
                        receipt.deposit_cents,
                        replacement,
                        _now(),
                    ),
                )
                store.audit(
                    actor,
                    "asset.create",
                    "asset",
                    cursor.lastrowid,
                    f"{code} at {cleaned_depot} from purchase order {po_id} line {receipt.line_id}",
                )
                received_codes.append(code)
            conn.execute(
                "UPDATE purchase_order_lines SET received_quantity = received_quantity + ? "
                "WHERE id = ?",
                (receipt.quantity, receipt.line_id),
            )
        totals = store.fetch_one(
            "SELECT COALESCE(SUM(quantity), 0) AS ordered, "
            "COALESCE(SUM(received_quantity), 0) AS received "
            "FROM purchase_order_lines WHERE po_id = ?",
            (po_id,),
        )
        complete = totals is not None and int(totals["received"]) >= int(totals["ordered"])
        conn.execute(
            "UPDATE purchase_orders SET status = ? WHERE id = ?",
            ("received" if complete else "partially_received", po_id),
        )
        store.audit(
            actor,
            "purchase_order.receive",
            "purchase_order",
            po_id,
            f"received {len(received_codes)} assets at {cleaned_depot}: "
            + ", ".join(received_codes),
        )
        result = _order_dict(store, _order_row(store, po_id))
        result["received_asset_codes"] = received_codes
        return result
