"""Caller-supplied discount code definitions, validated and normalised.

The registry lives with the caller (see the ``discount_codes`` module
docstring for the no-table design); this layer turns each raw mapping
into a typed :class:`Definition` or refuses it typed, so pricing and
applying only ever see sound definitions. Code text is case-insensitive
and stored upper-case, a definition carries exactly one of ``percent``
or ``fixed_cents``, and validity bounds are half-open like every other
window here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from kitward import ledger
from kitward.errors import NotFoundError, ValidationError
from kitward.markers import evaluation_moment
from kitward.money import require_cents
from kitward.timeparse import format_instant, parse_instant, require_window
from kitward.validation import require_code, require_int

__all__ = [
    "Definition",
    "definition",
    "lookup",
    "moment",
    "validated",
]

DEFINITION_FIELDS = frozenset(
    {"percent", "fixed_cents", "min_spend_cents", "valid_from", "expires_at", "max_uses"}
)


@dataclass(frozen=True)
class Definition:
    code: str
    kind: str  # "percent" or "fixed"
    percent: int | None
    fixed_cents: int | None
    min_spend_cents: int
    valid_from: datetime | None
    expires_at: datetime | None
    max_uses: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "kind": self.kind,
            "percent": self.percent,
            "fixed_cents": self.fixed_cents,
            "min_spend_cents": self.min_spend_cents,
            "valid_from": format_instant(self.valid_from) if self.valid_from else None,
            "expires_at": format_instant(self.expires_at) if self.expires_at else None,
            "max_uses": self.max_uses,
        }


def moment(value: datetime | None, *, field: str = "now") -> datetime:
    # An offset-less tzinfo is naive in effect: converting it would read
    # the wall time in the host's local zone, so the same input would
    # mean different instants on different machines. A broken tzinfo
    # (raising, non-timedelta, or an offset of a day or more) and an
    # instant whose UTC equivalent is unrepresentable are refused the
    # same way, typed, rather than crashing or being guessed at.
    if isinstance(value, datetime) and value.tzinfo is not None:
        try:
            offset = value.utcoffset()
        except Exception as exc:  # a broken tzinfo must not crash raw
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time") from exc
        if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(
            hours=24
        ):
            raise ValidationError(f"{field} needs an explicit offset", code="bad_time")
        try:
            value.astimezone(timezone.utc)
        except OverflowError as exc:
            raise ValidationError(
                f"{field} is outside the representable range", code="bad_time"
            ) from exc
    return evaluation_moment(value, field=field)


def bound(value: Any, *, field: str) -> datetime | None:
    """A validity bound from a definition: aware datetime or ISO text."""
    if value is None:
        return None
    if isinstance(value, str):
        return parse_instant(value, field=field)
    return moment(value, field=field)


def definition(code: str, raw: Any) -> Definition:
    if not isinstance(raw, Mapping):
        raise ValidationError(
            f"discount code {code!r} must be defined by a mapping, got {raw!r}",
            code="bad_discount_code",
        )
    # Keys need not be text; sorting mixed types would crash raw, so
    # order by the rendered name and render non-text keys as reprs.
    unknown = sorted(
        set(raw) - DEFINITION_FIELDS,
        key=lambda key: key if isinstance(key, str) else repr(key),
    )
    if unknown:
        names = ", ".join(key if isinstance(key, str) else repr(key) for key in unknown)
        raise ValidationError(
            f"discount code {code!r} has unknown fields: {names}",
            code="unknown_field",
        )
    has_percent = raw.get("percent") is not None
    has_fixed = raw.get("fixed_cents") is not None
    if has_percent == has_fixed:
        raise ValidationError(
            f"discount code {code!r} needs exactly one of percent or fixed_cents",
            code="bad_discount_code",
        )
    percent: int | None = None
    fixed_cents: int | None = None
    if has_percent:
        percent = require_int(raw["percent"], field="percent", minimum=1, maximum=90)
    else:
        fixed_cents = ledger.require_storable_cents(
            require_cents(raw["fixed_cents"], field="fixed_cents", minimum=1),
            field="fixed_cents",
        )
    min_spend_cents = ledger.require_storable_cents(
        require_cents(raw.get("min_spend_cents", 0), field="min_spend_cents", minimum=0),
        field="min_spend_cents",
    )
    valid_from = bound(raw.get("valid_from"), field="valid_from")
    expires_at = bound(raw.get("expires_at"), field="expires_at")
    if valid_from is not None and expires_at is not None:
        require_window(valid_from, expires_at, field=f"discount code {code!r} validity")
    max_uses = raw.get("max_uses")
    if max_uses is not None:
        max_uses = require_int(max_uses, field="max_uses", minimum=1)
    return Definition(
        code=code,
        kind="percent" if has_percent else "fixed",
        percent=percent,
        fixed_cents=fixed_cents,
        min_spend_cents=min_spend_cents,
        valid_from=valid_from,
        expires_at=expires_at,
        max_uses=max_uses,
    )


def validated(codes: Mapping[str, Mapping[str, Any]]) -> dict[str, Definition]:
    if not isinstance(codes, Mapping):
        raise ValidationError(
            f"discount codes must be a mapping of code to definition, got {codes!r}",
            code="bad_discount_code",
        )
    definitions: dict[str, Definition] = {}
    for raw_code, raw in codes.items():
        code = require_code(raw_code, field="discount code").upper()
        if code in definitions:
            raise ValidationError(
                f"discount code {code!r} is defined more than once (code text is case-insensitive)",
                code="bad_discount_code",
            )
        definitions[code] = definition(code, raw)
    return definitions


def lookup(definitions: dict[str, Definition], code: str) -> Definition:
    cleaned = require_code(code, field="discount code").upper()
    found = definitions.get(cleaned)
    if found is None:
        raise NotFoundError(f"discount code {cleaned!r} is not defined", code="discount_not_found")
    return found
