"""Rate card definitions: the caller-held card, validated and normalised.

A card carries two optional scopes, ``customers`` and ``categories``,
each mapping a code to a rule with exactly one of ``percent`` (1-90,
taken off the standard daily rate) or ``daily_rate_cents`` (a fixed
daily rate replacing the standard one outright). Validation refuses
unknown scopes and fields, duplicate codes after trimming, and rules
carrying both options or neither; rules naming customers or
categories that do not exist are kept, because a card is a standing
price list for many customers and most of it is legitimately unused
on any one call.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kitward import ledger
from kitward.errors import ValidationError
from kitward.money import percent_of, require_cents
from kitward.validation import _shown_value, require_code, require_int

SCOPES = ("customers", "categories")
RULE_FIELDS = frozenset({"percent", "daily_rate_cents"})


@dataclass(frozen=True)
class Rule:
    scope: str  # "customer" or "category"
    code: str
    kind: str  # "percent" or "fixed_daily"
    percent: int | None
    daily_rate_cents: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "percent": self.percent,
            "daily_rate_cents": self.daily_rate_cents,
        }

    def card_daily_rate_cents(self, standard_daily_rate_cents: int) -> int:
        if self.percent is not None:
            return standard_daily_rate_cents - percent_of(standard_daily_rate_cents, self.percent)
        assert self.daily_rate_cents is not None  # exactly one kind, by validation
        return self.daily_rate_cents


@dataclass(frozen=True)
class Card:
    customers: dict[str, Rule]
    categories: dict[str, Rule]


def unknown_names(raw: Mapping[Any, Any], known: Any) -> list[str]:
    """Unknown keys rendered for a refusal, ordered by rendered name.

    Keys need not be text; sorting mixed types would crash raw, so
    order by the rendered name and render non-text keys as reprs.
    """
    unknown = sorted(
        set(raw) - set(known),
        key=lambda key: key if isinstance(key, str) else repr(key),
    )
    return [key if isinstance(key, str) else repr(key) for key in unknown]


def rule(scope: str, code: str, raw: Any) -> Rule:
    if not isinstance(raw, Mapping):
        raise ValidationError(
            f"rate card rule for {scope} {code!r} must be a mapping, got {_shown_value(raw)}",
            code="bad_rate_card",
        )
    unknown = unknown_names(raw, RULE_FIELDS)
    if unknown:
        raise ValidationError(
            f"rate card rule for {scope} {code!r} has unknown fields: {', '.join(unknown)}",
            code="unknown_field",
        )
    has_percent = raw.get("percent") is not None
    has_fixed = raw.get("daily_rate_cents") is not None
    if has_percent == has_fixed:
        raise ValidationError(
            f"rate card rule for {scope} {code!r} needs exactly one of percent or daily_rate_cents",
            code="bad_rate_card",
        )
    percent: int | None = None
    daily_rate_cents: int | None = None
    if has_percent:
        percent = require_int(raw["percent"], field="percent", minimum=1, maximum=90)
    else:
        daily_rate_cents = ledger.require_storable_cents(
            require_cents(raw["daily_rate_cents"], field="daily_rate_cents", minimum=0),
            field="daily_rate_cents",
        )
    return Rule(
        scope=scope,
        code=code,
        kind="percent" if has_percent else "fixed_daily",
        percent=percent,
        daily_rate_cents=daily_rate_cents,
    )


def scope_rules(scope: str, raw: Any) -> dict[str, Rule]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValidationError(
            f"rate card {scope}s must be a mapping of code to rule, got {_shown_value(raw)}",
            code="bad_rate_card",
        )
    rules: dict[str, Rule] = {}
    for raw_code, raw_rule in raw.items():
        code = require_code(raw_code, field=f"{scope}_code")
        if code in rules:
            raise ValidationError(
                f"rate card defines {scope} {code!r} more than once",
                code="bad_rate_card",
            )
        rules[code] = rule(scope, code, raw_rule)
    return rules


def validated(rate_card: Mapping[str, Any]) -> Card:
    if not isinstance(rate_card, Mapping):
        raise ValidationError(
            "rate card must be a mapping with customers/categories scopes, "
            f"got {_shown_value(rate_card)}",
            code="bad_rate_card",
        )
    unknown = unknown_names(rate_card, SCOPES)
    if unknown:
        raise ValidationError(
            f"rate card has unknown scopes: {', '.join(unknown)}",
            code="unknown_field",
        )
    return Card(
        customers=scope_rules("customer", rate_card.get("customers")),
        categories=scope_rules("category", rate_card.get("categories")),
    )


def validate_rate_card(rate_card: Mapping[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Validate a caller-supplied card and return it normalised.

    Both scopes are always present, codes are sorted, and each rule
    gains its ``kind`` with an explicit ``None`` for the option not
    chosen. Nothing is stored — the caller keeps the card and passes
    it on every call. Existence of the named customers and categories
    is not checked here; see the module docstring for why unused
    rules are ignored rather than refused.
    """
    card = validated(rate_card)
    return {
        "customers": {code: card.customers[code].as_dict() for code in sorted(card.customers)},
        "categories": {code: card.categories[code].as_dict() for code in sorted(card.categories)},
    }
