"""Exact money handling. All amounts are integer USD cents.

Parsing goes through Decimal and refuses fractional cents, thousands
separators, exponent notation and blank strings instead of guessing.
"""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

from kitward.errors import ValidationError
from kitward.validation import _shown_value

# [0-9], not \d: \d also matches Arabic-Indic digits, which
# Decimal accepts, so an Eastern-Arabic amount would land
# silently instead of being refused by name below.
_AMOUNT = re.compile(r"^-?[0-9]+(\.[0-9]{1,2})?$")
# A decimal comma, as a semicolon-separated spreadsheet export writes
# it (300,00), with or without thousands groups in front of it:
# dot-separated (1.250,75), space-separated, including every Unicode
# space such exports use — non-breaking, narrow non-breaking, the
# U+2000-U+200A family (thin, figure, hair, six-per-em, em and kin),
# the medium mathematical space U+205F (2 750,50), the ogham space
# mark U+1680 and the ideographic space U+3000 — or separated by a
# tab a pasted column left behind, apostrophe-separated as Swiss
# exports write it (3'125,25, with a straight or curly apostrophe),
# or underscore-separated (4_500,75). Three digits after the comma
# would be a thousands separator instead, so that shape keeps the
# generic refusal unless a decimal point settles it (the US shape
# 5,600.85, named as a thousands comma below).
_THOUSANDS_SEPARATORS = r"[. \t\u00a0\u1680\u202f\u2000-\u200a\u205f\u3000'\u2019_]"
# The same group separators without the dot: in front of a decimal
# point the dot is the decimal point itself, so the corrected
# example for 6_000.85 must drop only the underscore and keep the
# point (6000.85) — dropping both would write a hundredfold amount.
_GROUP_SEPARATORS = r"[ \t\u00a0\u1680\u202f\u2000-\u200a\u205f\u3000'\u2019_]"
_DECIMAL_COMMA = re.compile(
    rf"^-?([0-9]+|[0-9]{{1,3}}({_THOUSANDS_SEPARATORS})[0-9]{{3}}(\2[0-9]{{3}})*),[0-9]{{1,2}}$"
)
# Thousands groups in front of a decimal point instead of a comma:
# the US comma shape (5,600.85) and the space/apostrophe/underscore
# shapes (5 600.85). A dot is left out: 1.250.75 is no locale's
# amount, so it keeps the generic refusal.
_US_THOUSANDS_COMMA = re.compile(r"^-?[0-9]{1,3}(,[0-9]{3})+\.[0-9]{1,2}$")
# The same comma grouping with no decimal part needs at least two
# groups: a single comma before three digits (6,000) could equally
# be a decimal comma with three places, so that shape is named as
# ambiguous below instead of corrected to one reading.
_US_GROUPED_INTEGER = re.compile(r"^-?[0-9]{1,3}(,[0-9]{3}){2,}$")
_SPACE_THOUSANDS = re.compile(rf"^-?[0-9]{{1,3}}({_GROUP_SEPARATORS}[0-9]{{3}})+(\.[0-9]{{1,2}})?$")
# Indian (lakh/crore) grouping: the last group has three digits and
# every group before it has two (6,00,000.85, 12,34,567.89), as an
# Indian spreadsheet export writes it. At least two commas, so the
# shape cannot be mistaken for the US grouping above.
_INDIAN_GROUPING = re.compile(r"^-?[0-9]{1,2}(,[0-9]{2})+,[0-9]{3}(\.[0-9]{1,2})?$")
# Dots grouping thousands, repeated (6.000.000) or in front of a
# decimal point (6.000.85). A single dot before three digits
# (6.000) is left to the ambiguous shape below: it could equally
# be a decimal point with three places.
_DOT_THOUSANDS = re.compile(r"^-?[0-9]{1,3}(\.[0-9]{3}){2,}$")
_DOT_THOUSANDS_DECIMAL = re.compile(r"^-?[0-9]{1,3}(\.[0-9]{3})+\.[0-9]{1,2}$")
# One dot or comma before exactly three digits and nothing after:
# thousands grouping (6.000 is 6000) or three decimal places
# (6.000 is 6.00). Both readings are named; neither is guessed, so
# the amount is never silently shrunk a thousandfold.
_AMBIGUOUS_SEPARATOR = re.compile(r"^(-?[0-9]{1,3})([.,])([0-9]{3})$")
# More than two decimal places behind a longer whole part
# (6000.850, 1200.005): named as the places it carries, and as
# fractional cents when the extra digits are not all zeros, rather
# than rounded to the nearest cent.
_EXTRA_DECIMAL_PLACES = re.compile(r"^(-?[0-9]+\.[0-9]{2})([0-9]+)$")
# The same behind a decimal comma (6000,850): three places after a
# comma whose whole part is too long to be a thousands group.
_EXTRA_DECIMAL_COMMA_PLACES = re.compile(r"^(-?[0-9]+,[0-9]{2})([0-9]+)$")
# Arabic-Indic digits (U+0660-U+0669) and Extended Arabic-Indic
# digits (U+06F0-U+06F9), the Arabic decimal separator U+066B and
# the Arabic thousands separator U+066C — the thousands separator
# also on its own between Western digits (6٬000.85). Such an amount
# is refused by name with the Western-digit correction, never
# silently transliterated.
_ARABIC_DIGITS = {
    **{chr(0x0660 + digit): str(digit) for digit in range(10)},
    **{chr(0x06F0 + digit): str(digit) for digit in range(10)},
}
# Fullwidth digits (U+FF10-U+FF19), as a CJK input method writes
# them, with the fullwidth full stop U+FF0E and comma U+FF0C.
_FULLWIDTH_DIGITS = {chr(0xFF10 + digit): str(digit) for digit in range(10)}
# Invisible characters pasted between digit groups: they group
# thousands without showing, so the refusal names the character
# the clerk cannot see in the amount.
_INVISIBLE_SEPARATORS = {
    "\u200b": "a zero-width space",
    "\u200c": "a zero-width non-joiner",
    "\u200d": "a zero-width joiner",
    "\u2060": "a word joiner",
    "\ufeff": "a zero-width no-break space",
}


def _refuse(message: str, code: str = "bad_money") -> ValidationError:
    """Build the typed refusal every money check raises; wording stays local."""
    return ValidationError(message, code=code)


def _corrected(western: str) -> str | None:
    """The plain amount a recognized foreign shape is written as here.

    ``None`` when the shape is not a plain amount, a decimal-comma
    amount, or a thousands-grouped amount at all — that shape keeps
    the generic refusal rather than a guessed correction.
    """
    if _AMOUNT.match(western):
        return western
    if _DECIMAL_COMMA.match(western):
        return re.sub(_THOUSANDS_SEPARATORS, "", western).replace(",", ".")
    if _US_THOUSANDS_COMMA.match(western) or _US_GROUPED_INTEGER.match(western):
        return western.replace(",", "")
    if _INDIAN_GROUPING.match(western):
        return western.replace(",", "")
    if _DOT_THOUSANDS.match(western):
        return western.replace(".", "")
    if _DOT_THOUSANDS_DECIMAL.match(western):
        # Only the grouping dots drop; the last dot is the decimal
        # point, so 6.000.85 is written 6000.85, never 600085.
        head, _, tail = western.rpartition(".")
        return head.replace(".", "") + "." + tail
    if _SPACE_THOUSANDS.match(western):
        return re.sub(_GROUP_SEPARATORS, "", western)
    return None


def _ambiguous_readings(cleaned: str) -> tuple[str, str, str | None] | None:
    """Both readings of one separator before exactly three digits.

    Returns the separator (``dot`` or ``comma``), the thousands
    reading, and the decimal reading when it lands on exact cents
    (``None`` when three places would be fractional cents), or
    ``None`` when the shape is not the ambiguous one.
    """
    match = _AMBIGUOUS_SEPARATOR.match(cleaned)
    if match is None:
        return None
    whole, separator, fraction = match.groups()
    grouped = whole + fraction
    decimal = f"{whole}.{fraction[:2]}" if fraction[2] == "0" else None
    return ("dot" if separator == "." else "comma"), grouped, decimal


def _grouping_cause(western: str) -> str | None:
    """The grouping a transliterated amount also carries, if any.

    The correction drops Indian commas or grouping dots along with
    the foreign digits, so the refusal names that grouping too
    rather than showing a corrected amount that changed in a way
    the message never mentioned.
    """
    if _INDIAN_GROUPING.match(western):
        return "Indian (lakh) grouping"
    if _DOT_THOUSANDS.match(western) or _DOT_THOUSANDS_DECIMAL.match(western):
        return "dots as thousands separators"
    return None


def _arabic_amount(cleaned: str) -> tuple[str, str, str] | None:
    """The named cause, advice and corrected example for an Arabic amount.

    ``None`` when the text carries no Arabic digit or separator, or
    when what remains after transliteration is not a plain amount
    at all — that shape keeps the generic refusal rather than a
    guessed correction.
    """
    has_digits = any(char in _ARABIC_DIGITS for char in cleaned)
    has_decimal = "\u066b" in cleaned
    has_thousands = "\u066c" in cleaned
    if not has_digits and not has_decimal and not has_thousands:
        return None
    western = "".join(_ARABIC_DIGITS.get(char, char) for char in cleaned)
    western = western.replace("\u066c", "").replace("\u066b", ".")
    if western.startswith("."):
        # An amount opening with the separator has no whole
        # part; the correction writes the zero it is missing
        # (0.50), never a guess at
        # a different whole part.
        western = "0" + western
    corrected = _corrected(western)
    if corrected is None:
        return None
    causes = []
    if has_digits:
        causes.append("Eastern Arabic digits")
    if has_decimal:
        causes.append("the Arabic decimal separator (\u066b)")
    if has_thousands:
        causes.append("the Arabic thousands separator (\u066c)")
    grouping = _grouping_cause(western)
    if grouping is not None:
        causes.append(grouping)
    if has_digits:
        advice = "write it with Western digits and a decimal point instead"
    elif has_decimal and has_thousands:
        advice = "write it with a decimal point and without the thousands separator instead"
    elif has_decimal:
        advice = "write it with a decimal point instead"
    else:
        advice = "write it without the separator instead"
    return " and ".join(causes), advice, corrected


def _fullwidth_amount(cleaned: str) -> tuple[str, str, str] | None:
    """The named cause, advice and corrected example for a fullwidth amount."""
    if not any(char in _FULLWIDTH_DIGITS for char in cleaned):
        return None
    western = "".join(_FULLWIDTH_DIGITS.get(char, char) for char in cleaned)
    western = western.replace("\uff0e", ".").replace("\uff0c", ",")
    corrected = _corrected(western)
    if corrected is None:
        return None
    causes = ["fullwidth digits"]
    if "\uff0e" in cleaned:
        causes.append("a fullwidth decimal point")
    if "\uff0c" in cleaned:
        causes.append("a fullwidth comma")
    grouping = _grouping_cause(western)
    if grouping is not None:
        causes.append(grouping)
    advice = "write it with Western digits and a decimal point instead"
    return " and ".join(causes), advice, corrected


def _invisible_amount(cleaned: str) -> tuple[str, str, str] | None:
    """The named cause, advice and corrected example for an invisible grouping.

    A zero-width space or word joiner between digit groups shows
    as nothing in the file, so the generic refusal leaves the
    clerk staring at an amount that looks plain; naming the
    character is the fix they can act on.
    """
    named: list[str] = []
    for char in cleaned:
        name = _INVISIBLE_SEPARATORS.get(char)
        if name is not None and name not in named:
            named.append(name)
    if not named:
        return None
    stripped = "".join(char for char in cleaned if char not in _INVISIBLE_SEPARATORS)
    corrected = _corrected(stripped)
    if corrected is None:
        return None
    advice = "write it without the separator instead"
    if "," in stripped:
        advice = "write it without the separator and with a decimal point instead"
    cause = " and ".join(named) + " as a thousands separator"
    grouping = _grouping_cause(stripped)
    if grouping is not None:
        cause += " and " + grouping
    return cause, advice, corrected


def _other_digit_amount(cleaned: str) -> tuple[str, str, str] | None:
    """The named cause, advice and corrected example for other digits.

    Bengali or Devanagari digits, mathematical digits and circled
    digits each read as the plain digit they stand for, so the
    refusal names the character and shows the Western-digit amount
    instead of leaving a generic message over digits the clerk can
    read perfectly well. A character is only read this way when
    Unicode names it a digit with a single-digit value: a circled
    number ten or a superscript is not one digit of an amount, so
    those shapes keep the generic refusal. Eastern Arabic and
    fullwidth digits, their separators and invisible groupings are
    read along too, so an amount mixing them with these digits
    still names every cause instead of falling back to generic.
    """
    named: list[str] = []
    families: set[str] = set()
    western: list[str] = []
    for char in cleaned:
        if char in _ARABIC_DIGITS:
            western.append(_ARABIC_DIGITS[char])
            if "Eastern Arabic digits" not in named:
                named.append("Eastern Arabic digits")
            continue
        if char in _FULLWIDTH_DIGITS:
            western.append(_FULLWIDTH_DIGITS[char])
            if "fullwidth digits" not in named:
                named.append("fullwidth digits")
            continue
        if char == "\u066b":
            western.append(".")
            if "the Arabic decimal separator (\u066b)" not in named:
                named.append("the Arabic decimal separator (\u066b)")
            continue
        if char == "\u066c":
            if "the Arabic thousands separator (\u066c)" not in named:
                named.append("the Arabic thousands separator (\u066c)")
            continue
        if char == "\uff0e":
            western.append(".")
            if "a fullwidth decimal point" not in named:
                named.append("a fullwidth decimal point")
            continue
        if char == "\uff0c":
            western.append(",")
            if "a fullwidth comma" not in named:
                named.append("a fullwidth comma")
            continue
        if char in _INVISIBLE_SEPARATORS:
            cause = _INVISIBLE_SEPARATORS[char] + " as a thousands separator"
            if cause not in named:
                named.append(cause)
            continue
        if char.isascii():
            western.append(char)
            continue
        name = unicodedata.name(char, "")
        value = unicodedata.digit(char, None)
        if value is None or " DIGIT " not in name:
            western.append(char)
            continue
        western.append(str(value))
        family = name.rsplit(" ", 1)[0]
        if family not in families:
            families.add(family)
            named.append(f"a {name.lower()} ({char}, U+{ord(char):04X})")
    if not named:
        return None
    western_text = "".join(western)
    corrected = _corrected(western_text)
    advice = "write it with Western digits and a decimal point instead"
    if corrected is not None:
        grouping = _grouping_cause(western_text)
        if grouping is not None:
            named.append(grouping)
        return " and ".join(named), advice, corrected
    ambiguous = _ambiguous_readings(western_text)
    if ambiguous is not None:
        separator, grouped, decimal = ambiguous
        decimal_name = "decimal point" if separator == "dot" else "decimal comma"
        named.append(f"a {separator} before three digits")
        if decimal is not None:
            readings = (
                f"{grouped} if the {separator} groups thousands, "
                f"{decimal} if it is a {decimal_name} with three places"
            )
        else:
            readings = (
                f"{grouped} if the {separator} groups thousands; as a "
                f"{decimal_name} with three places it would be "
                f"fractional cents"
            )
        return " and ".join(named), advice, readings
    extra_places = _EXTRA_DECIMAL_PLACES.match(western_text) or _EXTRA_DECIMAL_COMMA_PLACES.match(
        western_text
    )
    if extra_places is not None:
        plain, extra = extra_places.groups()
        places = 2 + len(extra)
        named.append(f"{places} decimal places")
        if extra.strip("0"):
            return (
                " and ".join(named),
                advice,
                "at most two places, never rounded from fractional cents",
            )
        return " and ".join(named), advice, plain.replace(",", ".")
    return None


def parse_money(text: str, *, field: str = "amount") -> int:
    """Parse a decimal amount such as ``12``, ``12.5`` or ``-3.25`` to cents."""
    cleaned = text.strip() if isinstance(text, str) else ""
    if not _AMOUNT.match(cleaned):
        foreign = (
            _arabic_amount(cleaned)
            or _fullwidth_amount(cleaned)
            or _invisible_amount(cleaned)
            or _other_digit_amount(cleaned)
        )
        if foreign is not None:
            named, advice, corrected = foreign
            raise _refuse(f"{field} {_shown_value(text)} uses {named}; {advice} ({corrected})")
        if _US_THOUSANDS_COMMA.match(cleaned) or _US_GROUPED_INTEGER.match(cleaned):
            corrected = cleaned.replace(",", "")
            raise _refuse(
                f"{field} {_shown_value(text)} uses a thousands comma; write it "
                f"without the comma instead ({corrected})"
            )
        if _INDIAN_GROUPING.match(cleaned):
            corrected = cleaned.replace(",", "")
            raise _refuse(
                f"{field} {_shown_value(text)} uses Indian (lakh) grouping, "
                f"with a last group of three digits and groups of two before "
                f"it; write it without the commas instead ({corrected})"
            )
        if _DOT_THOUSANDS.match(cleaned) or _DOT_THOUSANDS_DECIMAL.match(cleaned):
            corrected = _corrected(cleaned)
            raise _refuse(
                f"{field} {_shown_value(text)} uses dots as thousands "
                f"separators; write it without the grouping dots instead "
                f"({corrected})"
            )
        if _SPACE_THOUSANDS.match(cleaned):
            corrected = re.sub(_GROUP_SEPARATORS, "", cleaned)
            raise _refuse(
                f"{field} {_shown_value(text)} uses a thousands separator; write "
                f"it without the separator instead ({corrected})"
            )
        decimal_comma = _DECIMAL_COMMA.match(cleaned)
        if decimal_comma:
            # The corrected example drops any thousands groups
            # (dot or space) and turns the decimal comma into the
            # decimal point: 1.250,75 is written 1250.75 here, and
            # 2 750,50 is written 2750.50. A grouped amount names
            # its thousands separator too, not only the comma, so
            # the clerk removes both.
            corrected = re.sub(_THOUSANDS_SEPARATORS, "", cleaned).replace(",", ".")
            if decimal_comma.group(2):
                cause = "a decimal comma and a thousands separator"
                advice = "with a decimal point and without the separator"
            else:
                cause = "a decimal comma"
                advice = "with a decimal point"
            raise _refuse(
                f"{field} {_shown_value(text)} uses {cause}; write it "
                f"{advice} instead ({corrected}) — "
                "a semicolon-separated spreadsheet export still writes "
                "amounts with a decimal point here"
            )
        ambiguous = _ambiguous_readings(cleaned)
        if ambiguous is not None:
            separator, grouped, decimal = ambiguous
            decimal_name = "decimal point" if separator == "dot" else "decimal comma"
            if decimal is not None:
                readings = (
                    f"group thousands ({grouped}) or be a {decimal_name} "
                    f"with three places ({decimal})"
                )
            else:
                readings = (
                    f"group thousands ({grouped}) or be a {decimal_name} "
                    f"with three places, which would be fractional cents"
                )
            raise _refuse(
                f"{field} {_shown_value(text)} uses a {separator} before "
                f"three digits, which could {readings}; write the amount "
                f"you mean without grouping and with at most two places "
                f"instead"
            )
        extra_places = _EXTRA_DECIMAL_PLACES.match(cleaned) or _EXTRA_DECIMAL_COMMA_PLACES.match(
            cleaned
        )
        if extra_places is not None:
            plain, extra = extra_places.groups()
            places = 2 + len(extra)
            if extra.strip("0"):
                raise _refuse(
                    f"{field} {_shown_value(text)} uses {places} decimal "
                    f"places, which would be fractional cents; amounts "
                    f"here have at most two places and are never rounded"
                )
            raise _refuse(
                f"{field} {_shown_value(text)} uses {places} decimal "
                f"places; write it with at most two places instead "
                f"({plain.replace(',', '.')})"
            )
        if cleaned in {"\u2014", "\u2013"}:
            dash = "em dash" if cleaned == "\u2014" else "en dash"
            raise _refuse(
                f"{field} {_shown_value(text)} is an {dash}, a placeholder "
                f"for a missing amount, not an actual amount; write the "
                f"actual amount instead"
            )
        parenthesised = re.match(r"^\((.+)\)$", cleaned)
        if parenthesised is not None:
            corrected = _corrected(parenthesised.group(1))
            if corrected is not None:
                raise _refuse(
                    f"{field} {_shown_value(text)} uses parentheses around "
                    f"the amount, as accounting exports write a negative "
                    f"amount; write it with a minus sign instead "
                    f"(-{corrected}) if it is negative, or without the "
                    f"parentheses ({corrected}) if it is not"
                )
        if cleaned.startswith("\u20ac") or cleaned.endswith("\u20ac"):
            rest = cleaned.strip("\u20ac").strip()
            corrected = _corrected(rest)
            if corrected is not None:
                cause = "a euro sign (\u20ac)"
                if "," in rest:
                    cause += " and a decimal comma"
                raise _refuse(
                    f"{field} {_shown_value(text)} uses {cause}; write the "
                    f"plain amount without the currency sign and with a "
                    f"decimal point instead ({corrected})"
                )
        doubled = re.match(r"^(-?[0-9]+)(\.\.|,,)([0-9]{1,2})$", cleaned)
        if doubled is not None:
            whole, separator, fraction = doubled.groups()
            kind = "decimal points" if separator == ".." else "decimal commas"
            raise _refuse(
                f"{field} {_shown_value(text)} uses two {kind} in a row; "
                f"write it with one decimal point instead "
                f"({whole}.{fraction})"
            )
        trailing_comma = re.match(r"^(-?[0-9]+),$|^(-?[0-9]+)\.$", cleaned)
        if trailing_comma is not None:
            whole = trailing_comma.group(1) or trailing_comma.group(2)
            separator = "comma" if cleaned.endswith(",") else "point"
            raise _refuse(
                f"{field} {_shown_value(text)} ends with a trailing "
                f"decimal {separator} and no digits after it; write it "
                f"without the {separator} instead ({whole})"
            )
        raise _refuse(
            f"{field} must be a plain decimal amount with at most two places, "
            f"got {_shown_value(text)}"
        )
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - regex already guards
        raise _refuse(f"{field} is not a number: {_shown_value(text)}") from exc
    cents = value * 100
    if cents != cents.to_integral_value():
        raise _refuse(f"{field} has fractional cents: {_shown_value(text)}")
    return int(cents)


def require_cents(value: int, *, field: str, minimum: int | None = None) -> int:
    """Validate an integer cent amount coming from code rather than text."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise _refuse(f"{field} must be integer cents, got {_shown_value(value)}")
    if minimum is not None and value < minimum:
        # An absurd magnitude must not be rendered into the message:
        # formatting it would hit the int-to-text digit limit and crash
        # raw instead of refusing typed.
        got = format_money(value) if value.bit_length() <= 63 else "an amount below the minimum"
        raise _refuse(f"{field} must be at least {format_money(minimum)}, got {got}")
    return value


def format_money(cents: int) -> str:
    """Format integer cents as a plain decimal string, e.g. ``-3.25``."""
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}{whole}.{part:02d}"


def percent_of(cents: int, percent: int) -> int:
    """Return ``percent`` percent of ``cents``, rounded half away from zero."""
    if percent < 0:
        raise _refuse("percent must not be negative", code="bad_percent")
    numerator = cents * percent
    quotient, remainder = divmod(abs(numerator), 100)
    if remainder >= 50:
        quotient += 1
    return quotient if numerator >= 0 else -quotient


def split_evenly(cents: int, parts: int) -> list[int]:
    """Split cents into ``parts`` shares that sum back exactly.

    The remainder cents go to the earliest shares, one each, so the split is
    deterministic and auditable.
    """
    if parts <= 0:
        raise _refuse("parts must be positive", code="bad_split")
    base, remainder = divmod(cents, parts)
    return [base + 1 if index < remainder else base for index in range(parts)]
