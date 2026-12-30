"""Small shared validators. Every failure is a typed ValidationError."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta, timezone

from kitward.errors import ValidationError

_CODE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

MAX_ID = 2**63 - 1


def checked_id(
    value: int,
    *,
    field: str,
    wording: str = "must be a whole number",
    range_wording: str | None = "is out of range",
) -> int:
    """A stored row id, refused by name without rendering the value.

    Hand-checked so an absurd digit count is refused typed instead of
    crashing while an error message formats it. ``range_wording``
    separates the out-of-range refusal from the not-a-whole one.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field} {wording}", code="bad_int")
    if not 1 <= value <= MAX_ID:
        raise ValidationError(f"{field} {range_wording or wording}", code="bad_int")
    return value


def _cleaned(value: str, *, field: str, max_length: int) -> str:
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ValidationError(f"{field} is longer than {max_length} characters", code="too_long")
    return cleaned


def require_text(value: str, *, field: str, max_length: int = 200) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must not be blank", code="blank")
    return _cleaned(value, field=field, max_length=max_length)


def optional_text(value: str | None, *, field: str, max_length: int = 500) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", code="bad_text")
    return _cleaned(value, field=field, max_length=max_length)


def _shown_int(value: int) -> str:
    """Render an integer for an error, unless it is absurdly large.

    Formatting an integer with thousands of digits raises ``ValueError``
    at Python's conversion limit, which would turn a typed refusal into
    a crash; such a value is described, never rendered.
    """
    return str(value) if value.bit_length() <= 64 else "an out-of-range integer"


def _shown_value(value: object) -> str:
    """Render a refused value for an error, bounded in length.

    A huge string (or container) rendered whole would make the refusal
    itself the payload; such a value is described, never echoed.
    """
    if type(value) is int:
        return _shown_int(value)
    if isinstance(value, str):
        return repr(value) if len(value) <= 60 else f"a {len(value)}-character value"
    if value is None or isinstance(value, (bool, float)):
        return repr(value)
    return f"a {type(value).__name__} value"


def require_code(value: str, *, field: str = "code") -> str:
    """Human codes are short, speakable and safe to print on a label."""
    cleaned = require_text(value, field=field, max_length=64)
    if not _CODE.match(cleaned):
        raise ValidationError(
            f"{field} may use letters, digits, dot, dash and underscore, got {_shown_value(value)}",
            code="bad_code",
        )
    return cleaned


def checked_codes(
    codes: Sequence[str] | None,
    *,
    field: str,
    wording: str,
    cap: int | None = None,
    cap_wording: str = "",
    bare_bytes: bool = True,
) -> list[str]:
    """Validate a code sequence; a bare string is one code, not many.

    The size cap is checked before any code is validated, so an
    oversized selection is refused without scanning all of it first.
    """
    if codes is None:
        return []
    if (
        isinstance(codes, str)
        or (bare_bytes and isinstance(codes, bytes))
        or not isinstance(codes, Sequence)
    ):
        raise ValidationError(f"{field} {wording}", code="bad_code")
    if cap is not None and len(codes) > cap:
        raise ValidationError(cap_wording, code="selection_too_large")
    return [require_code(code, field=field) for code in codes]


def require_int(
    value: int, *, field: str, minimum: int | None = None, maximum: int | None = None
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field} must be a whole number, got {_shown_value(value)}", code="bad_int"
        )
    for bound, wording, breached in (
        (minimum, "at least", minimum is not None and value < minimum),
        (maximum, "at most", maximum is not None and value > maximum),
    ):
        if breached and bound is not None:
            raise ValidationError(
                f"{field} must be {wording} {_shown_int(bound)}, got {_shown_int(value)}",
                code="bad_int",
            )
    return value


def require_choice(value: str, choices: Iterable[str], *, field: str) -> str:
    allowed = tuple(choices)
    if value not in allowed:
        shown = _shown_value(value)
        raise ValidationError(
            f"{field} must be one of {', '.join(allowed)}, got {shown}", code="bad_choice"
        )
    return value


def checked_choice(value: str, choices: tuple[str, ...], *, field: str) -> str:
    # Checked by hand, not require_choice: its message embeds the value,
    # and formatting an integer with thousands of digits raises ValueError.
    if value not in choices:
        raise ValidationError(f"{field} must be one of {', '.join(choices)}", code="bad_choice")
    return value


def checked_optional_text(value: str, *, field: str, max_length: int = 500) -> str:
    # optional_text alone would silently default None to ""; these
    # arguments have real defaults, so explicit non-text is refused.
    if not isinstance(value, str):
        raise ValidationError(f"{field} must be text", code="bad_text")
    return optional_text(value, field=field, max_length=max_length)


def checked_range(value: int, *, field: str, low: int, high: int) -> int:
    # Hand-checked: an absurd digit count is refused unrendered, so it
    # never reaches Python's integer text conversion limit.
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValidationError(f"{field} must be a whole number {low}-{high}", code="bad_int")
    return value


def bounded_whole(
    value: int,
    *,
    field: str,
    minimum: int,
    maximum: int,
    type_message: str | None = None,
    range_message: str | None = None,
) -> int:
    # Checked by hand so an absurd digit count is refused typed
    # instead of crashing while the offending value is rendered.
    # Callers whose refusal wording differs pass it in; the check
    # itself lives here once.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(type_message or f"{field} must be a whole number", code="bad_int")
    if value < minimum or value > maximum:
        raise ValidationError(
            range_message or f"{field} must be between {minimum} and {maximum}",
            code="bad_int",
        )
    return value


def bounded_check(template: str, *, default_low: int | None = None) -> Callable[..., int]:
    """A bounded whole-number check with one historical refusal wording.

    ``template`` carries ``{field}``, ``{low}`` and ``{high}``; the
    bound arguments keep each caller's names (``low``/``high`` or
    ``minimum``/``maximum``). Hand-checked so an absurd digit count
    is refused without ever rendering the offending value.
    """

    def check(
        value: int,
        *,
        field: str,
        low: int | None = None,
        high: int | None = None,
        minimum: int | None = None,
        maximum: int | None = None,
    ) -> int:
        lo = low if low is not None else minimum if minimum is not None else default_low
        hi = high if high is not None else maximum
        assert lo is not None and hi is not None  # every caller names both bounds
        message = template.format(field=field, low=lo, high=hi)
        return bounded_whole(
            value,
            field=field,
            minimum=lo,
            maximum=hi,
            type_message=message,
            range_message=message,
        )

    return check


def checked_instant(
    value: datetime,
    *,
    field: str,
    aware_message: str,
    fractional_message: str,
    offset_message: str | None = None,
    fractional_before_range: bool = False,
    fractional_first: bool = False,
) -> datetime:
    """An aware whole-second instant, refused typed, never rendered.

    A tzinfo whose ``utcoffset()`` returns None is naive in effect:
    comparing it with stored UTC instants crashes raw, and formatting
    it would silently read the wall time in the host's local zone. A
    tzinfo that raises, returns a non-timedelta or claims a day-wide
    offset is broken the same way. Stored instants have second
    precision; accepting a fractional instant would price or compare
    time that is never recorded.
    """
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationError(aware_message, code="bad_time")
    if fractional_first and value.microsecond:
        raise ValidationError(fractional_message, code="bad_time")
    broken = aware_message if offset_message is None else offset_message
    try:
        offset = value.utcoffset()
    except Exception as exc:  # a broken tzinfo must not crash raw
        raise ValidationError(broken, code="bad_time") from exc
    if not isinstance(offset, timedelta) or not -timedelta(hours=24) < offset < timedelta(hours=24):
        raise ValidationError(broken, code="bad_time")
    if fractional_before_range and value.microsecond:
        raise ValidationError(fractional_message, code="bad_time")
    try:
        value.astimezone(timezone.utc)
    except OverflowError as exc:
        # The UTC equivalent leaves the representable range, so the
        # instant could never be stored or compared safely.
        raise ValidationError(
            f"{field} is outside the representable range", code="bad_time"
        ) from exc
    if value.microsecond:
        raise ValidationError(fractional_message, code="bad_time")
    return value


def require_aware(
    moment: datetime,
    *,
    field: str,
    aware_message: str | None = None,
    fractional_message: str | None = None,
    fractional_before_range: bool = False,
    whole_second: bool = True,
) -> datetime:
    """An aware instant in the caller's historical words.

    ``whole_second=False`` keeps a caller that always accepted
    fractional seconds accepting them; the offset law still applies.
    """
    if not whole_second and isinstance(moment, datetime):
        checked_instant(
            moment.replace(microsecond=0),
            field=field,
            aware_message=aware_message
            or f"{field} must be an aware datetime with an explicit offset",
            fractional_message=fractional_message or f"{field} must not carry fractional seconds",
            fractional_before_range=fractional_before_range,
        )
        return moment
    return checked_instant(
        moment,
        field=field,
        aware_message=aware_message or f"{field} must be an aware datetime with an explicit offset",
        fractional_message=fractional_message or f"{field} must not carry fractional seconds",
        fractional_before_range=fractional_before_range,
    )


def require_actor(actor: str) -> str:
    """Every mutation is attributed; an anonymous write is refused."""
    return require_text(actor, field="actor", max_length=120)


def reject_unknown_fields(record: dict[str, object], allowed: Iterable[str], *, where: str) -> None:
    # Keys may be mixed-type or huge; order and render them boundedly so
    # the refusal itself never crashes or echoes the payload whole.
    unknown = sorted(
        key if isinstance(key, str) and len(key) <= 60 else _shown_value(key)
        for key in set(record) - set(allowed)
    )
    if unknown:
        raise ValidationError(
            f"{where} has unknown fields: {', '.join(unknown)}", code="unknown_field"
        )


# Characters that show as nothing in a code or serial, so the same
# plate spelled with one of them inside would otherwise register as
# a second machine beside the first. A name may carry a joiner as
# part of its spelling; an identifier may not. Import and manual
# entry (the screen forms and the add commands) share these checks,
# so a spelling one path refuses cannot slip in through the other.
_INVISIBLE_IDENTIFIER_CHARS = {
    "\u00ad": "a soft hyphen",
    "\u061c": "an Arabic letter mark",
    "\u200b": "a zero-width space",
    "\u200c": "a zero-width non-joiner",
    "\u200d": "a zero-width joiner",
    "\u200e": "a left-to-right mark",
    "\u200f": "a right-to-left mark",
    "\u2060": "a word joiner",
    "\ufeff": "a zero-width no-break space",
}
# Spaces that look like an ordinary space but are not one, as a
# spreadsheet or web export writes them. Inside a code or serial
# one of them makes the same plate look like a different machine,
# exactly as an invisible character does; an ordinary space in a
# serial stays allowed, because the clerk can see it.
_LOOKALIKE_SPACE_CHARS = {
    "\u00a0": "a non-breaking space",
    "\u1680": "an ogham space mark",
    "\u2000": "an en quad",
    "\u2001": "an em quad",
    "\u2002": "an en space",
    "\u2003": "an em space",
    "\u2004": "a three-per-em space",
    "\u2005": "a four-per-em space",
    "\u2006": "a six-per-em space",
    "\u2007": "a figure space",
    "\u2008": "a punctuation space",
    "\u2009": "a thin space",
    "\u200a": "a hair space",
    "\u202f": "a narrow non-breaking space",
    "\u205f": "a medium mathematical space",
    "\u3000": "an ideographic space",
}
_HIDDEN_IDENTIFIER_CHARS = {**_INVISIBLE_IDENTIFIER_CHARS, **_LOOKALIKE_SPACE_CHARS}
# Invisible or control characters that must not sit inside a stored
# name either: the letters around one may be intact, but the stored
# text carries a character nobody can see on screen or on a label,
# and exports it raw. The joiner/non-joiner Arabic and Persian
# spelling uses (U+200C/U+200D) are not in this set and still land.
INVISIBLE_NAME_CONTROLS = {
    "\u00ad": "U+00AD soft hyphen",
    "\u034f": "U+034F combining grapheme joiner",
    "\u061c": "U+061C Arabic letter mark",
    "\u180e": "U+180E Mongolian vowel separator",
    "\u200e": "U+200E left-to-right mark",
    "\ufffe": "U+FFFE noncharacter",
    "\uffff": "U+FFFF noncharacter",
}


def invisible_name_control(char: str) -> str | None:
    """The named invisible/control character ``char`` is, if it is one."""
    named = INVISIBLE_NAME_CONTROLS.get(char)
    if named is not None:
        return named
    if (
        "\u2060" <= char <= "\u2064"
        or "\u206a" <= char <= "\u206f"
        or "\ufff9" <= char <= "\ufffb"
        or "\ufe00" <= char <= "\ufe0f"
        or "\U000e0100" <= char <= "\U000e01ef"
    ):
        # Word joiner and invisible operators, the deprecated
        # format controls, interlinear annotation anchors and
        # variation selectors all show as nothing in a name, so
        # the stored text would carry a character nobody can see
        # on screen or on a label and export it raw.
        name = unicodedata.name(char, "format character").lower()
        return f"U+{ord(char):04X} {name}"
    if char == "\U000e0001" or "\U000e0020" <= char <= "\U000e007f":
        name = unicodedata.name(char, "tag character").lower()
        return f"U+{ord(char):04X} {name}"
    return None


# Cyrillic and Greek letters that look exactly like a Latin letter
# (and, for a few, like a digit too): a Cyrillic capital O
# (U+041E) inside ``SN11-001`` reads as that plate, so spelled
# that way the same machine would register a second time beside
# the first, exactly as with an invisible character. Each entry
# names the script, the
# Latin letter it looks like, and the digit it also looks like
# where there is one. Letters with no Latin look-alike (Arabic
# plate letters included) are untouched.
_LOOKALIKE_LETTER_CHARS: dict[str, tuple[str, str, str | None]] = {
    # Cyrillic capitals and small letters.
    "\u0410": ("Cyrillic", "A", None),
    "\u0412": ("Cyrillic", "B", None),
    "\u0421": ("Cyrillic", "C", None),
    "\u0415": ("Cyrillic", "E", None),
    "\u041d": ("Cyrillic", "H", None),
    "\u041a": ("Cyrillic", "K", None),
    "\u041c": ("Cyrillic", "M", None),
    "\u041e": ("Cyrillic", "O", "0"),
    "\u0420": ("Cyrillic", "P", None),
    "\u0422": ("Cyrillic", "T", None),
    "\u0425": ("Cyrillic", "X", None),
    "\u0406": ("Cyrillic", "I", "1"),
    "\u0408": ("Cyrillic", "J", None),
    "\u0405": ("Cyrillic", "S", "5"),
    "\u0430": ("Cyrillic", "a", None),
    "\u0441": ("Cyrillic", "c", None),
    "\u0435": ("Cyrillic", "e", None),
    "\u043e": ("Cyrillic", "o", "0"),
    "\u0440": ("Cyrillic", "p", None),
    "\u0445": ("Cyrillic", "x", None),
    "\u0443": ("Cyrillic", "y", None),
    "\u0456": ("Cyrillic", "i", "1"),
    "\u0458": ("Cyrillic", "j", None),
    "\u0455": ("Cyrillic", "s", "5"),
    "\u04bb": ("Cyrillic", "h", None),
    # Greek capitals and small letters.
    "\u0391": ("Greek", "A", None),
    "\u0392": ("Greek", "B", None),
    "\u0395": ("Greek", "E", None),
    "\u0397": ("Greek", "H", None),
    "\u0399": ("Greek", "I", "1"),
    "\u039a": ("Greek", "K", None),
    "\u039c": ("Greek", "M", None),
    "\u039d": ("Greek", "N", None),
    "\u039f": ("Greek", "O", "0"),
    "\u03a1": ("Greek", "P", None),
    "\u03a4": ("Greek", "T", None),
    "\u03a7": ("Greek", "X", None),
    "\u0396": ("Greek", "Z", None),
    "\u03b1": ("Greek", "a", None),
    "\u03b9": ("Greek", "i", "1"),
    "\u03ba": ("Greek", "k", None),
    "\u03bc": ("Greek", "u", None),
    "\u03bd": ("Greek", "v", None),
    "\u03bf": ("Greek", "o", "0"),
    "\u03c1": ("Greek", "p", None),
    "\u03c4": ("Greek", "t", None),
    "\u03c7": ("Greek", "x", None),
    "\u03c9": ("Greek", "w", None),
    # O shapes from other scripts that read as the letter or zero.
    "\u0555": ("Armenian", "O", "0"),
    "\u13be": ("Cherokee", "O", "0"),
    # A Cherokee letter whose glyph is the Latin S at counter
    # distance, so that spelling of the plate reads as the stored one.
    "\u13da": ("Cherokee", "S", None),
    # Small-capital Latin letters read as the stored plate,
    # only set smaller.
    "\u1d00": ("small-capital Latin", "A", None),
    "\u0299": ("small-capital Latin", "B", None),
    "\u1d04": ("small-capital Latin", "C", None),
    "\u1d05": ("small-capital Latin", "D", None),
    "\u1d07": ("small-capital Latin", "E", None),
    "\ua730": ("small-capital Latin", "F", None),
    "\u0262": ("small-capital Latin", "G", None),
    "\u029c": ("small-capital Latin", "H", None),
    "\u026a": ("small-capital Latin", "I", None),
    "\u1d0a": ("small-capital Latin", "J", None),
    "\u1d0b": ("small-capital Latin", "K", None),
    "\u029f": ("small-capital Latin", "L", None),
    "\u1d0d": ("small-capital Latin", "M", None),
    "\u0274": ("small-capital Latin", "N", None),
    "\u1d0f": ("small-capital Latin", "O", None),
    "\u1d18": ("small-capital Latin", "P", None),
    "\ua7af": ("small-capital Latin", "Q", None),
    "\u0280": ("small-capital Latin", "R", None),
    "\ua731": ("small-capital Latin", "S", None),
    "\u1d1b": ("small-capital Latin", "T", None),
    "\u1d1c": ("small-capital Latin", "U", None),
    "\u1d20": ("small-capital Latin", "V", None),
    "\u1d21": ("small-capital Latin", "W", None),
    "\u028f": ("small-capital Latin", "Y", None),
    "\u1d22": ("small-capital Latin", "Z", None),
}
# Dash look-alikes: a hyphen, minus or en dash where the plate has
# an ordinary dash reads as the same plate.
_DASH_LOOKALIKE_CHARS = {
    "\u2010": "a hyphen (U+2010)",
    "\u2011": "a non-breaking hyphen (U+2011)",
    "\u2012": "a figure dash (U+2012)",
    "\u2013": "an en dash (U+2013)",
    "\u2014": "an em dash (U+2014)",
    "\u2212": "a minus sign (U+2212)",
    "\ufe58": "a small em dash (U+FE58)",
    "\ufe63": "a small hyphen-minus (U+FE63)",
    "\uff0d": "a fullwidth hyphen-minus (U+FF0D)",
}


def _wide_lookalike(char: str) -> tuple[str, str] | None:
    """Description and ordinary spelling of a wider look-alike, if any.

    Beyond the Cyrillic/Greek table: mathematical and circled
    letters and digits (their compatibility spelling is the plain
    ASCII character), digits from other scripts (Bengali or
    Arabic-Indic digits read as the same number), and dash
    look-alikes. A character with no plain reading, Arabic plate
    letters included, returns ``None`` and is untouched.
    """
    if char in _DASH_LOOKALIKE_CHARS:
        return _DASH_LOOKALIKE_CHARS[char], "-"
    if char.isascii():
        return None
    folded = unicodedata.normalize("NFKC", char)
    if len(folded) == 1 and folded.isascii() and (folded.isalnum() or folded in ".-_"):
        name = unicodedata.name(char, "look-alike character").lower()
        return f"a {name} ({char}, U+{ord(char):04X})", folded
    if char.isdecimal():
        name = unicodedata.name(char, "other-script digit").lower()
        return f"a {name} ({char}, U+{ord(char):04X})", str(unicodedata.digit(char))
    return None


def _lookalike_replacement(value: str, index: int) -> str:
    """The Latin letter or digit the look-alike at ``index`` reads as.

    A look-alike that could be a letter or a digit (a Cyrillic
    capital O, U+041E) reads as the digit when it sits among
    digits (inside ``SN11-001`` it is the middle ``0``) and as
    the letter beside letters (inside ``DPO-1`` it is the ``O``).
    """
    _script, letter, digit = _LOOKALIKE_LETTER_CHARS[value[index]]
    if digit is None:
        return letter
    neighbours = value[max(0, index - 1) : index] + value[index + 1 : index + 2]
    if any(char.isdigit() for char in neighbours) and not any(
        char.isalpha() for char in neighbours
    ):
        return digit
    return letter


def cleaned_identifier(value: str) -> str:
    """``value`` as the plate or code it reads as, in ordinary characters.

    Hidden characters are removed, look-alike letters become the
    Latin letter or digit they read as, and repeated spaces
    collapse to the single space a clerk can see and count.
    """
    parts: list[str] = []
    for index, char in enumerate(value):
        if char in _HIDDEN_IDENTIFIER_CHARS:
            continue
        if invisible_name_control(char) is not None:
            continue
        if unicodedata.category(char).startswith("M"):
            # A combining mark (an acute accent over the S of
            # ``S\u0301N13-001``) reads as the plain letter at
            # counter distance; the cleaned spelling is that letter.
            continue
        if char == "\t":
            # A tab reads as spacing on the plate; the cleaned
            # spelling shows the single space it stands for.
            parts.append(" ")
            continue
        if char in _LOOKALIKE_LETTER_CHARS:
            parts.append(_lookalike_replacement(value, index))
            continue
        wide = _wide_lookalike(char)
        parts.append(wide[1] if wide is not None else char)
    cleaned = "".join(parts)
    while "  " in cleaned:
        cleaned = cleaned.replace("  ", " ")
    return cleaned.strip()


def serial_keys(serial: str) -> list[str]:
    """The spellings a stored serial collides with, case aside.

    A serial stored before these refusals existed may carry a
    hidden character, a look-alike letter or repeated spaces; its
    cleaned spelling (both readings of an ambiguous look-alike,
    letter and digit) still collides with the clean plate, so the
    same machine cannot register twice through the old spelling.
    """
    cleaned = cleaned_identifier(serial)
    keys = [cleaned.casefold()]
    ambiguous = [
        index
        for index, char in enumerate(serial)
        if char in _LOOKALIKE_LETTER_CHARS and _LOOKALIKE_LETTER_CHARS[char][2] is not None
    ]
    if ambiguous and len(ambiguous) <= 4:
        # Every letter/digit reading of the ambiguous look-alikes.
        variants = [""]
        for index, char in enumerate(serial):
            if char in _HIDDEN_IDENTIFIER_CHARS:
                continue
            if index in ambiguous:
                _script, letter, digit = _LOOKALIKE_LETTER_CHARS[char]
                variants = [
                    variant + choice for variant in variants for choice in (letter, digit or letter)
                ]
            elif char in _LOOKALIKE_LETTER_CHARS:
                variants = [variant + _LOOKALIKE_LETTER_CHARS[char][1] for variant in variants]
            else:
                variants = [variant + char for variant in variants]
        for variant in variants:
            key = cleaned_identifier(variant).casefold()
            if key not in keys:
                keys.append(key)
    return keys


def refuse_hidden_identifier(value: object, *, field: str, code: str) -> None:
    """Refuse a code or serial carrying a hidden character, naming it.

    Hidden means invisible (a zero-width space), a look-alike
    space (a non-breaking space), a Cyrillic or Greek letter that
    looks like a Latin letter or digit (a Cyrillic capital O,
    U+041E, inside ``SN11-001``), or repeated ordinary spaces
    (``SN11  002`` beside ``SN11 002``): any of them makes the
    same plate register as a second machine. The cleaned
    spelling is shown
    so the clerk can see the plate the file meant; the entry is
    refused rather than silently rewritten, because which
    spelling is on the machine is theirs to confirm.
    """
    if not isinstance(value, str):
        return
    named: list[str] = []
    invisible = lookalike = False
    for char in value:
        name = _HIDDEN_IDENTIFIER_CHARS.get(char)
        if name is None:
            continue
        invisible = invisible or char in _INVISIBLE_IDENTIFIER_CHARS
        lookalike = lookalike or char in _LOOKALIKE_SPACE_CHARS
        if name not in named:
            named.append(name)
    lookalikes: list[str] = []
    for index, char in enumerate(value):
        entry = _LOOKALIKE_LETTER_CHARS.get(char)
        if entry is None:
            continue
        script = entry[0]
        described = (
            f"a {script} {char} (U+{ord(char):04X}) that looks like "
            f"{_lookalike_replacement(value, index)!r}"
        )
        if described not in lookalikes:
            lookalikes.append(described)
    for char in value:
        if char in _LOOKALIKE_LETTER_CHARS:
            continue
        wide = _wide_lookalike(char)
        if wide is None:
            continue
        described = f"{wide[0]} that reads as {wide[1]!r}"
        if described not in lookalikes:
            lookalikes.append(described)
    for index, char in enumerate(value):
        control_name = invisible_name_control(char)
        if control_name is not None and char not in _HIDDEN_IDENTIFIER_CHARS:
            described = f"an invisible or control character ({control_name})"
            if described not in lookalikes:
                lookalikes.append(described)
            continue
        if unicodedata.category(char).startswith("M"):
            mark = unicodedata.name(char, "combining mark").lower()
            over = value[index - 1] if index else ""
            described = (
                f"a combining mark ({mark}, U+{ord(char):04X})"
                + (f" over {over!r}" if over else "")
                + ", so it reads as the plain letter"
            )
            if described not in lookalikes:
                lookalikes.append(described)
    tab_inside = "\t" in value.strip()
    repeated_spaces = "  " in value.strip()
    if not named and not lookalikes and not repeated_spaces and not tab_inside:
        return
    problems: list[str] = []
    if named:
        if invisible and lookalike:
            shows = "shows as nothing or looks like an ordinary space"
        elif lookalike:
            shows = "looks like an ordinary space but is not one"
        else:
            shows = "shows as nothing"
        problems.append(f"contains {' and '.join(named)}, which {shows}")
    if lookalikes:
        problems.append(f"contains {' and '.join(lookalikes)}")
    if tab_inside:
        problems.append("contains a tab character inside it")
    if repeated_spaces:
        problems.append("contains repeated spaces (two or more spaces in a row)")
    cleaned = cleaned_identifier(value)
    if field != "serial":
        # A code never carries a space at all, single or repeated.
        cleaned = cleaned.replace(" ", "")
    if named and not lookalikes and not repeated_spaces and not tab_inside:
        if invisible and lookalike:
            hidden = "hidden character"
        elif lookalike:
            hidden = "look-alike space"
        else:
            hidden = "invisible character"
        fix = (
            f"write it as {cleaned!r} without the {hidden}"
            if cleaned
            else f"leave it empty if it is unknown, without the {hidden}"
        )
    elif cleaned:
        fix = f"write it as {cleaned!r} in ordinary Latin letters, digits and single spaces"
    else:
        fix = "leave it empty if it is unknown"
    raise ValidationError(
        f"{field} {' and '.join(problems)}, which would make the same "
        f"{field} look like a different one; {fix}",
        code=code,
    )


def refuse_nameless_name(value: object, *, field: str = "name") -> None:
    """Refuse a name with no letter or digit in it, as missing.

    Two zero-width spaces are not blank to ``str.strip``, so such
    a name would land as a customer who shows as nobody on every
    screen and label; a name of Arabic vowel marks with no letter
    under them, or of tatweel elongation strokes alone, shows as
    nobody the same way. A name with real letters around a
    joiner or under its vowel marks (Arabic spelling) is
    untouched; only a name with no letter or digit at all is
    refused, naming what it is made of.
    """
    if not isinstance(value, str):
        return
    named: list[str] = []
    for char in value:
        name = _INVISIBLE_IDENTIFIER_CHARS.get(char)
        if name is not None and name not in named:
            named.append(name)
    if named:
        visible = "".join(char for char in value if char not in _INVISIBLE_IDENTIFIER_CHARS).strip()
        if not visible:
            raise ValidationError(
                f"{field} is made only of invisible characters ({', '.join(named)}) "
                f"and shows as nothing; write the actual {field}",
                code="blank",
            )
    for char in value:
        named_control = invisible_name_control(char)
        if named_control is not None:
            raise ValidationError(
                f"{field} contains an invisible or control character "
                f"({named_control}) inside it, which nobody can see on "
                f"screen or on a label; remove it and write the actual {field}",
                code="blank",
            )
    stripped = value.strip()
    if not stripped:
        return
    # A spreadsheet placeholder for a missing name is not a person:
    # ``null``, ``N/A`` or ``None`` in the name column means the
    # exporting program had no name, so it is refused as missing
    # naming the marker, in any letter case.
    if stripped.casefold() in {
        "null",
        "none",
        "n/a",
        "na",
        "n.a.",
        "nil",
        "nan",
        "undefined",
        "tbd",
        "unknown",
        "missing",
        "(blank)",
        "غير معروف",
        "no name",
        "unnamed",
        "xxx",
        "0",
        "tba",
        "pending",
        "n/a.",
        "بدون اسم",
        "لا يوجد",
        "مجهول",
    }:
        raise ValidationError(
            f"{field} is {stripped!r}, a placeholder for a missing "
            f"{field}, not an actual {field}; write the actual {field}",
            code="blank",
        )
    # A control character (NUL and kin) or a line/paragraph
    # separator inside a name breaks every export row it lands in,
    # so the name is refused naming the character.
    for char in stripped:
        if unicodedata.category(char) in {"Cc", "Zl", "Zp"} or char == "\u0085":
            name = unicodedata.name(char, "control character").lower()
            raise ValidationError(
                f"{field} contains a {name} (U+{ord(char):04X}) inside "
                f"it, which breaks exported rows; remove it and write "
                f"the actual {field}",
                code="blank",
            )
    # Tatweel (U+0640) counts as a letter to Unicode, but alone it
    # is only an elongation stroke with nothing to elongate.
    if any(char != "\u0640" and unicodedata.category(char)[0] in "LN" for char in stripped):
        return
    marks = [char for char in stripped if not char.isspace()]
    if all(char == "\u0640" for char in marks):
        described = "tatweel elongation strokes (U+0640)"
    elif all(unicodedata.category(char).startswith("M") for char in marks):
        mark_names = ", ".join(
            dict.fromkeys(unicodedata.name(char, "unnamed mark").lower() for char in marks)
        )
        described = f"combining marks ({mark_names})"
    else:
        described = ", ".join(
            dict.fromkeys(unicodedata.name(char, "unnamed character").lower() for char in marks)
        )
    raise ValidationError(
        f"{field} is made only of {described} and contains no letter "
        f"or digit; write the actual {field}",
        code="blank",
    )
