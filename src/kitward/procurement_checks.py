"""Purchase-order boundary checks: fields, lines and instants."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kitward.errors import ValidationError
from kitward.ledger import require_storable_cents
from kitward.money import require_cents
from kitward.validation import MAX_ID as MAX_ID
from kitward.validation import (
    bounded_check,
    reject_unknown_fields,
    require_code,
    require_text,
)
from kitward.validation import checked_optional_text as checked_optional_text
from kitward.validation import require_aware as require_aware

LINE_FIELDS = ("category_code", "description", "quantity", "unit_cost_cents")
MAX_LINES = 1000


checked_int = bounded_check("{field} must be a whole number between {low} and {high}")


def checked_po_id(po_id: int) -> int:
    return checked_int(po_id, field="po_id", minimum=1, maximum=MAX_ID)


@dataclass(frozen=True)
class OrderLine:
    category_code: str
    description: str
    quantity: int
    unit_cost_cents: int


def fields(
    raw: Mapping[str, Any], required: tuple[str, ...], allowed: tuple[str, ...], where: str
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValidationError(f"{where} must be a mapping of fields", code="bad_record")
    record = dict(raw)
    if any(not isinstance(key, str) for key in record):
        raise ValidationError(f"{where} has unknown fields", code="unknown_field")
    reject_unknown_fields(record, allowed, where=where)
    missing = [field for field in required if field not in record]
    if missing:
        raise ValidationError(
            f"{where} is missing fields: {', '.join(missing)}", code="missing_field"
        )
    return record


def checked_lines(lines: Sequence[Mapping[str, Any]]) -> list[OrderLine]:
    if isinstance(lines, (str, bytes)) or not isinstance(lines, Sequence) or not lines:
        raise ValidationError("a purchase order needs at least one line", code="empty_lines")
    if len(lines) > MAX_LINES:
        raise ValidationError(
            f"a purchase order may have at most {MAX_LINES} lines", code="too_many_lines"
        )
    checked = []
    for index, raw in enumerate(lines):
        record = fields(raw, LINE_FIELDS, LINE_FIELDS, f"line {index + 1}")
        checked.append(
            OrderLine(
                category_code=require_code(record["category_code"], field="category_code"),
                description=require_text(record["description"], field="description"),
                quantity=checked_int(
                    record["quantity"], field="quantity", minimum=1, maximum=100_000
                ),
                # Storable cap first: require_cents renders the value in its
                # refusal, which crashes on absurd digit counts.
                unit_cost_cents=require_cents(
                    require_storable_cents(record["unit_cost_cents"], field="unit_cost_cents"),
                    field="unit_cost_cents",
                    minimum=0,
                ),
            )
        )
    return checked
