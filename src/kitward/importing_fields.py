"""Field validation for registry import rows.

The field layer of registry import: each exported field is checked
with the same rules as the domain before the row is inserted, and a
bad value is a typed row error rather than a crash or a silent
default. Row orchestration lives in ``kitward.importing``.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from kitward.errors import ValidationError
from kitward.importing_parse import INTEGER_TEXT
from kitward.ledger import MAX_AMOUNT_CENTS, require_storable_cents
from kitward.money import parse_money, require_cents
from kitward.store import utc_now
from kitward.timeparse import format_instant, parse_instant
from kitward.validation import require_int

ASSET_STATUSES = ("available", "maintenance", "retired", "lost")
MAX_SQLITE_INT = 2**63 - 1

FRACTIONAL_SECONDS = re.compile(r"[T ]\d{2}:\d{2}:\d{2}[.,]\d")


def storable_cents(value: Any, *, field: str) -> int:
    """Non-negative cents within the ledger bound, as a row error.

    The bound is checked before formatting anything, so an integer with
    thousands of digits is refused rather than crashing message
    formatting on Python's int-to-text limit.
    """
    # Type and magnitude are checked before require_cents formats
    # anything: a negative integer with thousands of digits, or a
    # container holding one, must be a row error, not a crash inside
    # message formatting on Python's int-to-text limit.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be integer cents", code="bad_money")
    if abs(value) > MAX_AMOUNT_CENTS:
        raise ValidationError(f"{field} is too large to store", code="bad_money")
    cents = require_cents(value, field=field, minimum=0)
    return require_storable_cents(cents, field=field)


def _decimal_cents(value: Any, *, field: str) -> int:
    """A natural decimal amount (``300.00``) as exact cents.

    Text goes through :func:`parse_money`, which refuses more than
    two decimal places rather than rounding a clerk's amount. JSON
    numbers are whole or decimal units, never cents. Absurd magnitudes
    are refused before any conversion that could crash formatting.
    """
    if isinstance(value, bool):
        raise ValidationError(f"{field} must be a decimal amount", code="bad_money")
    if isinstance(value, int):
        if abs(value) > MAX_AMOUNT_CENTS // 100:
            raise ValidationError(f"{field} is too large to store", code="bad_money")
        return value * 100
    if isinstance(value, float):
        amount = Decimal(str(value))
        exponent = amount.as_tuple().exponent
        if not amount.is_finite() or not isinstance(exponent, int) or exponent < -2:
            raise ValidationError(
                f"{field} must be a plain decimal amount with at most two places",
                code="bad_money",
            )
        if abs(amount) > MAX_AMOUNT_CENTS // 100:
            raise ValidationError(f"{field} is too large to store", code="bad_money")
        return int(amount * 100)
    if isinstance(value, str):
        whole = value.strip().lstrip("-").split(".", 1)[0]
        if len(whole) > 15:
            raise ValidationError(f"{field} is too large to store", code="bad_money")
        return parse_money(value, field=field)
    raise ValidationError(f"{field} must be a decimal amount", code="bad_money")


def money_field(
    record: dict[str, Any],
    cents_field: str,
    *aliases: str,
    required_field: bool = False,
) -> int:
    """One money value from its cents field or a natural alias.

    The exported ``*_cents`` integer form and the clerk's decimal
    alias (``credit_limit`` for ``credit_limit_cents``) are both
    accepted. Naming the same amount twice is fine; naming two
    different amounts is a row error, never a silent pick. A field
    that is present but blank is also a row error: blank is not an
    amount, and guessing one (an empty ``credit_limit`` read as 0,
    which means no credit limit is enforced) would invent the
    clerk's decision. A JSON ``null`` is the same empty value in
    another spelling, so it is refused by field name too rather
    than guessed as 0. With ``required_field`` an absent field is
    refused the same way — a customer row with no credit field at
    all must not land as "no limit" either; only an explicit 0
    means that.
    """
    found: list[tuple[str, int]] = []
    blank: list[str] = []

    def is_blank(value: Any) -> bool:
        return value == "" or (isinstance(value, str) and not value.strip())

    def refuse_null(name: str) -> None:
        if name in ("credit_limit", "credit_limit_cents"):
            raise ValidationError(
                f"{name} is null; write an amount, or 0 for no credit limit, "
                "rather than leaving it empty",
                code="bad_money",
            )
        raise ValidationError(
            f"{name} is null; write an amount rather than leaving it empty",
            code="bad_money",
        )

    cents_value = record.get(cents_field)
    if cents_field in record and cents_value is None:
        refuse_null(cents_field)
    if cents_field in record and is_blank(cents_value):
        blank.append(cents_field)
    elif cents_value is not None:
        found.append((cents_field, storable_cents(cents_value, field=cents_field)))
    for alias in aliases:
        if alias not in record:
            continue
        alias_value = record.get(alias)
        if alias_value is None:
            refuse_null(alias)
        if is_blank(alias_value):
            blank.append(alias)
            continue
        cents = _decimal_cents(alias_value, field=alias)
        found.append((alias, storable_cents(cents, field=alias)))
    if not found:
        if blank:
            name = blank[0]
            if name in ("credit_limit", "credit_limit_cents"):
                raise ValidationError(
                    f"{name} is empty; write an amount, or 0 for no credit limit, "
                    "rather than leaving it blank",
                    code="missing_field",
                )
            raise ValidationError(
                f"{name} is empty; write an amount rather than leaving it blank",
                code="missing_field",
            )
        if required_field:
            if cents_field == "credit_limit_cents":
                raise ValidationError(
                    "credit_limit is missing; write an amount, or 0 for no "
                    "credit limit, rather than leaving it out",
                    code="missing_field",
                )
            raise ValidationError(f"{cents_field} is required", code="missing_field")
        return 0
    first_name, first_cents = found[0]
    for other_name, other_cents in found[1:]:
        if other_cents != first_cents:
            raise ValidationError(
                f"{first_name} and {other_name} disagree; give the amount once",
                code="conflicting_field",
            )
    return first_cents


def bounded_int(value: Any, *, field: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} must be a whole number", code="bad_int")
    if abs(value) > MAX_SQLITE_INT:
        raise ValidationError(f"{field} is too large to store", code="bad_int")
    return require_int(value, field=field, minimum=minimum, maximum=MAX_SQLITE_INT)


def flag(value: Any, *, field: str, default: bool) -> int:
    if value is None or value == "":
        return 1 if default else 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str) and value.strip().lower() in ("0", "1", "true", "false"):
        return 1 if value.strip().lower() in ("1", "true") else 0
    # The rejected value is not rendered: it may hold an integer with
    # thousands of digits, and formatting it must not crash the refusal.
    raise ValidationError(f"{field} must be 0 or 1", code="bad_flag")


def created_at(record: dict[str, Any]) -> str:
    value = record.get("created_at")
    if value is None or value == "":
        return format_instant(utc_now())
    if isinstance(value, str) and FRACTIONAL_SECONDS.search(value):
        # Stored instants are second-precision; truncating a fraction
        # silently would move the recorded creation time.
        raise ValidationError("created_at must not carry fractional seconds", code="bad_time")
    return format_instant(parse_instant(value, field="created_at"))


def check_exported_id(record: dict[str, Any]) -> None:
    value = record.get("id")
    if value is None or value == "":
        return
    if isinstance(value, str) and INTEGER_TEXT.match(value.strip()):
        if len(value.strip().lstrip("-")) > 18:
            raise ValidationError("id is too large to store", code="bad_int")
        value = int(value.strip())
    bounded_int(value, field="id", minimum=1)


def optional_int(record: dict[str, Any], field: str) -> Any:
    value = record.get(field)
    return 0 if value is None or value == "" else value


def required(record: dict[str, Any], field: str) -> Any:
    if field not in record or record[field] is None or record[field] == "":
        raise ValidationError(f"{field} is required", code="missing_field")
    return record[field]
