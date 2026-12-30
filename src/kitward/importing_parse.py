"""Parse import text into row dicts.

The parsing layer of registry import: JSON must be an array of
objects, CSV must start with a header row, and both refuse more than
``MAX_IMPORT_ROWS`` rows up front. Field-level validation happens
later, per row, in ``kitward.importing``.
"""

from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from typing import Any

from kitward.errors import ValidationError
from kitward.validation import invisible_name_control

# [0-9], not \d: int() accepts Arabic-Indic digits, so a
# cents column in Eastern Arabic digits would land silently.
INTEGER_TEXT = re.compile(r"^-?[0-9]+$")
# One import is one transaction; refuse unbounded files up front rather
# than holding the write lock while an arbitrary number of rows runs.
MAX_IMPORT_ROWS = 10_000
METER_FIELDS = frozenset({"meter_hours", "service_interval_hours", "last_service_meter"})


def formula_like(value: str) -> bool:
    """Whether a spreadsheet could read ``value`` as a formula."""
    stripped = value.lstrip(" \t\r\n")
    return bool(value) and (value[0] in "\t\r" or (bool(stripped) and stripped[0] in "=+-@"))


def unescape_csv_cell(value: str) -> str:
    """Remove the formula-injection prefix ``export_csv`` adds.

    Exactly one apostrophe is removed when what follows the run of
    leading apostrophes would otherwise be read as a spreadsheet
    formula, mirroring ``transfer_io._csv_safe`` exactly. That keeps
    the round trip lossless even for a stored value that itself
    begins with apostrophes before a formula-like remainder.
    """
    if value.startswith("'") and formula_like(value.lstrip("'")):
        return value[1:]
    return value


def _garbled_bytes(token: str) -> bytes:
    """The bytes a mojibake token stood for before it was saved again.

    Windows-1252 leaves five bytes (0x81, 0x8D, 0x8F, 0x90, 0x9D)
    without a letter, so a reader that maps them through anyway —
    as browsers and Latin-1 do — leaves the matching C1 control
    character (U+0081 and friends) in the text instead. Those
    controls stand for the byte of the same number; every other
    character goes back through Windows-1252.
    """
    raw = bytearray()
    for char in token:
        if "\u0080" <= char <= "\u009f":
            raw.append(ord(char))
        else:
            raw.extend(char.encode("cp1252"))
    return bytes(raw)


def _double_encoded_arabic(value: str) -> tuple[str, str] | None:
    """The garbled token and its reading, if ``value`` holds mojibake Arabic.

    Arabic saved as UTF-8, read back as Windows-1252 and saved again
    turns each letter into a pair such as ``Ø±`` (``ريم`` arrives as
    ``Ø±ÙŠÙ…``). Some letters carry a byte Windows-1252 has no letter
    for — ``ف`` in ``فؤاد`` — and arrive with a C1 control character
    in the pair instead. A token counts only when reversing that
    round trip lands back on Arabic letters, so a genuine ``Ø`` in a
    name such as ``Øyvind`` — which does not decode — is left alone.
    Tokens split on plain spaces only: U+0085 and U+00A0 can sit
    inside a garbled token, where ``str.split`` would cut it in two.
    """
    for token in re.split(r"[ \t\r\n]+", value):
        if "Ø" not in token and "Ù" not in token:
            continue
        try:
            repaired = _garbled_bytes(token).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if any("\u0600" <= char <= "\u06ff" for char in repaired):
            return token, repaired
    return None


# The characters Windows-1256 puts in the byte range 0x80-0xBF: the
# second half of a two-byte UTF-8 Arabic letter, read back through
# Windows-1256, always lands on one of these.
_CP1256_CONTINUATIONS = "".join(bytes([byte]).decode("cp1256") for byte in range(0x80, 0xC0))
_CP1256_GARBLED_RUN = re.compile("(?:[طظ][" + re.escape(_CP1256_CONTINUATIONS) + "]){2,}")
# Bidirectional embedding, override and isolate controls. They change
# how the stored text displays without changing what it says, so a
# name carrying one can show as a different name on screen and on a
# printed label. The joiner/non-joiner that Arabic and Persian
# spelling uses are not controls of this kind and still land as
# written; other invisible characters are refused separately in
# ``refuse_lost_letters``.
_BIDI_CONTROLS = {
    "\u202a": "U+202A LEFT-TO-RIGHT EMBEDDING",
    "\u202b": "U+202B RIGHT-TO-LEFT EMBEDDING",
    "\u202c": "U+202C POP DIRECTIONAL FORMATTING",
    "\u202d": "U+202D LEFT-TO-RIGHT OVERRIDE",
    "\u202e": "U+202E RIGHT-TO-LEFT OVERRIDE",
    "\u2066": "U+2066 LEFT-TO-RIGHT ISOLATE",
    "\u2067": "U+2067 RIGHT-TO-LEFT ISOLATE",
    "\u2068": "U+2068 FIRST STRONG ISOLATE",
    "\u2069": "U+2069 POP DIRECTIONAL ISOLATE",
}


def _cp1256_double_encoded_arabic(value: str) -> tuple[str, str] | None:
    """The garbled run and its reading, if ``value`` holds cp1256 mojibake.

    Arabic saved as UTF-8, read back as Windows-1256 (the Arabic
    Windows code page, not Windows-1252) and saved again turns each
    letter into a pair starting with ``ط`` or ``ظ`` — the two lead
    bytes of a UTF-8 Arabic letter in that code page — followed by
    a character from the 0x80-0xBF range, so ``سارة`` arrives as
    ``ط³ط§ط±ط©``. A run counts only when at least two such pairs sit
    together and reversing the round trip lands back on Arabic
    letters, so a genuine ``ط`` in a name, or a clean Arabic name
    whose own Windows-1256 bytes do not decode as UTF-8, is left
    alone.
    """
    for match in _CP1256_GARBLED_RUN.finditer(value):
        run = match.group()
        try:
            repaired = run.encode("cp1256").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if any("\u0600" <= char <= "\u06ff" for char in repaired):
            return run, repaired
    return None


def _cp720_double_encoded_arabic(value: str) -> tuple[str, str] | None:
    """The garbled token and its reading, if ``value`` holds cp720 mojibake.

    Arabic saved as UTF-8, read back as cp720 (the DOS Arabic code
    page) and saved again turns each letter into box-drawing pairs
    such as ``╪│`` (``سعاد`` arrives as ``╪│╪╣╪د╪»``), sometimes with
    a C1 control where the second byte had no printable letter. A
    token counts only when it carries box-drawing characters and
    reversing the round trip lands back on Arabic letters, so a
    genuine box-drawing character in a name is left alone.
    """
    for token in re.split(r"[ \t\r\n]+", value):
        if not any("\u2500" <= char <= "\u257f" for char in token):
            continue
        try:
            repaired = token.encode("cp720").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if any("\u0600" <= char <= "\u06ff" for char in repaired):
            return token, repaired
    return None


# Further legacy code pages an Arabic name can be garbled through:
# UTF-8 bytes read back as one of these and saved again. cp864 is
# another DOS Arabic page; cp1250/cp1251/koi8_r/cp866/mac_cyrillic
# are Central-European and Cyrillic pages a clerk's machine may
# default to, and the DOS pages cp737/cp850/cp852/cp855/cp857/
# cp860/cp861/cp862/cp863/cp865 and mac_roman garble the same way.
# Each garbles a two-byte Arabic letter into a pair of characters
# from that page, exactly as cp1256 and cp720 do.
_DOUBLE_ENCODING_CODECS = (
    "cp864",
    "cp1250",
    "cp1251",
    "koi8_r",
    "cp866",
    "mac_cyrillic",
    "cp737",
    "cp850",
    "cp852",
    "cp855",
    "cp857",
    "cp860",
    "cp861",
    "cp862",
    "cp863",
    "cp865",
    "mac_roman",
)


def _codec_double_encoded_arabic(value: str) -> tuple[str, str] | None:
    """The garbled token and its reading, if ``value`` holds mojibake.

    A token counts only when it is wholly non-ASCII, reversing one
    of the legacy code pages above lands back on Arabic letters
    alone, and at least two letters come back — so a genuine
    Cyrillic or Central-European name, whose bytes in its own code
    page do not decode as UTF-8 Arabic, is left alone.
    """
    for token in re.split(r"[ \t\r\n]+", value):
        if len(token) < 4 or token.isascii():
            continue
        if any(char.isascii() for char in token):
            continue
        for codec in _DOUBLE_ENCODING_CODECS:
            try:
                repaired = token.encode(codec).decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if len(repaired) >= 2 and all(
                "\u0600" <= char <= "\u06ff" and unicodedata.category(char).startswith("L")
                for char in repaired
            ):
                return token, repaired
    return None


def refuse_lost_letters(record: dict[str, Any]) -> None:
    """Refuse a row carrying U+FFFD, the replacement character.

    That character is what a lossy save leaves where a letter used
    to be, so the original text is already gone from the file.
    Importing it would store and re-export the loss marker as if it
    were the customer's name; the row is refused by field instead,
    and the good rows around it still land. Double-encoded Arabic
    (mojibake such as ``Ø±ÙŠÙ…``) is refused the same way: the file
    is valid UTF-8, but what it spells is the garbling, not the name.
    The same garbling through Windows-1256 (``سارة`` arriving as
    ``ط³ط§ط±ط©``) is refused the same way, and so is a bidirectional
    embedding, override or isolate control (U+202A-U+202E,
    U+2066-U+2069), which can make the stored text display as
    something else. A lone surrogate — half of a character, as a
    JSON ``\\ud83d`` escape with no partner parses — is refused the
    same way: it is not text any UTF-8 file can hold, and storing it
    would crash the insert instead of naming the row. A whole
    surrogate pair parses to the one character it spells and lands
    normally.
    """
    for field, value in record.items():
        if isinstance(field, str) and any("\ud800" <= char <= "\udfff" for char in field):
            # The field name itself is not rendered: printing the
            # surrogate half would crash the refusal report too.
            raise ValidationError(
                "a field name contains a lone surrogate (half of a "
                "character, such as a JSON \\ud83d escape with no "
                "partner): restore the original text, re-save the "
                "file as UTF-8, and import it again",
                code="bad_encoding",
            )
        if isinstance(field, str):
            for char in field:
                named = _BIDI_CONTROLS.get(char)
                if named is not None:
                    raise ValidationError(
                        "a field name contains a bidirectional text "
                        f"control ({named}) that can make it display as "
                        "something else: remove it, re-save the file as "
                        "UTF-8, and import it again",
                        code="bad_encoding",
                    )
        if not isinstance(value, str):
            continue
        shown = field if isinstance(field, str) and len(field) <= 64 else "a field"
        if any("\ud800" <= char <= "\udfff" for char in value):
            raise ValidationError(
                f"{shown} contains a lone surrogate (half of a "
                "character, such as a JSON \\ud83d escape with no "
                "partner): restore the original text, re-save the "
                "file as UTF-8, and import it again",
                code="bad_encoding",
            )
        if "\ufffd" in value:
            raise ValidationError(
                f"{shown} contains the replacement character �: some letters "
                "were already lost when this file was saved; restore the "
                "original text, re-save the file as UTF-8, and import it again",
                code="bad_encoding",
            )
        garbled = (
            _double_encoded_arabic(value)
            or _cp1256_double_encoded_arabic(value)
            or _cp720_double_encoded_arabic(value)
            or _codec_double_encoded_arabic(value)
        )
        if garbled is not None:
            token, repaired = garbled
            raise ValidationError(
                f"{shown} contains double-encoded garbled text {token!r}: "
                f"the Arabic was saved twice and reads as {repaired!r} once "
                "decoded; restore the original text, re-save the file as "
                "UTF-8, and import it again",
                code="bad_encoding",
            )
        for char in value:
            # A control character (NUL and kin) or a line/paragraph
            # separator inside a field breaks every exported row it
            # lands in, so the row is refused naming the character.
            if char not in "\t\r\n" and (
                unicodedata.category(char) in {"Cc", "Zl", "Zp"} or char == "\u0085"
            ):
                name = unicodedata.name(char, "control character").lower()
                raise ValidationError(
                    f"{shown} contains a {name} (U+{ord(char):04X}) "
                    "inside it, which breaks exported rows; remove "
                    "it, re-save the file as UTF-8, and import it again",
                    code="bad_encoding",
                )
            invisible = invisible_name_control(char)
            if invisible is not None and not (
                # A serial's invisible character is named by the
                # serial check that runs after this one (bad_serial,
                # with the cleaned plate shown), not as an encoding
                # fault: the file decoded fine, the plate is wrong.
                field == "serial"
                or (
                    field == "name"
                    and not any(unicodedata.category(other)[0] in "LN" for other in value)
                )
                or (
                    char == "\u2060"
                    and isinstance(field, str)
                    and (
                        field.endswith("_cents")
                        or field
                        in {
                            "credit_limit",
                            "daily_rate",
                            "deposit",
                            "replacement",
                            "replacement_value",
                        }
                    )
                )
            ):
                # A name made only of invisible characters is a
                # missing name, named as such by the name check
                # that runs after this one, not an encoding fault;
                # a word joiner grouping an amount is named by
                # the money check with its corrected amount.
                # The character itself is never rendered: it shows
                # as nothing, so the refusal names it by code point.
                raise ValidationError(
                    f"{shown} contains an invisible or control character "
                    f"({invisible}) inside it, which nobody can see on "
                    "screen or on a label; remove it, re-save the file "
                    "as UTF-8, and import it again",
                    code="bad_encoding",
                )
            named = _BIDI_CONTROLS.get(char)
            if named is not None:
                # The control itself is never rendered: printing it
                # would reorder the refusal report around it.
                raise ValidationError(
                    f"{shown} contains a bidirectional text control "
                    f"({named}) that can make the stored text display "
                    "as something else; remove it, re-save the file as "
                    "UTF-8, and import it again",
                    code="bad_encoding",
                )


def refuse_empty_row(record: dict[str, Any]) -> None:
    """Refuse a row whose every cell is blank, such as ``,,,``.

    A truly blank line never reaches here (the CSV reader skips it),
    but a row of separators is a row the clerk's file contains, so
    it is named by its row number like any other bad row instead of
    vanishing silently between good rows.
    """
    blank = all(
        value is None or (isinstance(value, str) and not value.strip()) for value in record.values()
    )
    if blank:
        raise ValidationError(
            "row is empty: every cell is blank; fill it in or delete the row",
            code="empty_row",
        )


def looks_like_utf32(raw: bytes) -> bool:
    """Whether ``raw`` is UTF-32 text, with or without a byte-order mark.

    UTF-32 must be named before UTF-16 is even considered: the
    little-endian mark ``FF FE 00 00`` starts with the UTF-16LE
    mark, so a UTF-32LE file was refused as UTF-16, and a
    big-endian file without a mark decoded as UTF-8 with three NUL
    bytes before every letter, failing as scattered single-letter
    fields that never named the encoding. Without a mark, the
    header, digits and separators of an import file are ASCII, so
    in each four-byte group three bytes are NUL on one side; Arabic
    names still carry two NUL bytes in the same half of the group.
    """
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return True
    sample = raw[:4096]
    groups = len(sample) // 4
    if groups < 4:
        return False
    little = sum(
        1
        for index in range(groups)
        if sample[4 * index + 2] == 0
        and sample[4 * index + 3] == 0
        and (sample[4 * index] or sample[4 * index + 1])
    )
    big = sum(
        1
        for index in range(groups)
        if sample[4 * index] == 0
        and sample[4 * index + 1] == 0
        and (sample[4 * index + 2] or sample[4 * index + 3])
    )
    return (little >= 4 and little * 4 >= groups * 3 and little > big * 4) or (
        big >= 4 and big * 4 >= groups * 3 and big > little * 4
    )


def looks_like_utf16(raw: bytes) -> bool:
    """Whether ``raw`` is UTF-16 text, with or without a byte-order mark.

    Excel's "Unicode text" save is UTF-16LE; without the mark its
    ASCII header still decodes as UTF-8, NUL bytes and all, and the
    import then fails as letter soup (``unknown_field``: c, o, n…)
    that never names the encoding. The mark, or NUL bytes sitting
    on one side of every character pair — the header, digits and
    separators of an import file are ASCII, so they carry a NUL
    half even beside Arabic names — names it instead. A UTF-32
    file is not UTF-16, even though its little-endian mark starts
    with the UTF-16LE mark.
    """
    if looks_like_utf32(raw):
        return False
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return True
    sample = raw[:4096]
    if len(sample) < 8:
        return False
    even_nuls = sample[0::2].count(b"\x00")
    odd_nuls = sample[1::2].count(b"\x00")
    pairs = len(sample) // 2
    return (odd_nuls >= 4 and odd_nuls * 4 >= pairs and odd_nuls > even_nuls * 4) or (
        even_nuls >= 4 and even_nuls * 4 >= pairs and even_nuls > odd_nuls * 4
    )


def reject_json_constant(name: str) -> Any:
    """Refuse the non-standard JSON constants Python otherwise accepts."""
    raise ValueError(f"non-standard JSON constant {name}")


def object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build a JSON object, refusing duplicate keys.

    ``json.loads`` otherwise keeps the last value silently, so a row
    naming a field twice would import a different value than the
    first occurrence describes.
    """
    record: dict[str, Any] = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"duplicate JSON key {key!r}")
        record[key] = value
    return record


# The OLE compound-file signature: a legacy .xls spreadsheet (or a
# .doc) saved or renamed as .csv. It is binary, so it must be named
# before any UTF-8 decode turns the refusal into encoding advice.
_OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")


def named_binary_file(raw: bytes) -> str | None:
    """What ``raw`` is, if it is a binary file sent as import text."""
    if raw.startswith(b"PK\x03\x04"):
        return "a ZIP-based spreadsheet (such as .xlsx)"
    if raw.startswith(b"%PDF-"):
        return "a PDF document"
    if raw.startswith(_OLE_MAGIC):
        return "an OLE compound file (such as a legacy .xls spreadsheet or .doc document)"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "a PNG image"
    if raw.startswith(b"\x1f\x8b"):
        return "a gzip-compressed file"
    if raw.startswith(b"SQLite format 3\x00"):
        return "a SQLite database file"
    return None


def _named_non_csv_text(text: str) -> str | None:
    """What ``text`` is, if it is RTF, HTML or a decoded OLE file.

    An RTF or HTML table saved as .csv otherwise fails as a
    backslash- or angle-bracket-delimited file, sending the clerk
    to re-save the wrong thing; an OLE file decoded through a
    legacy encoding on the screen is named the same way.
    """
    stripped = text.lstrip(" \t\r\n")
    if stripped.startswith("{\\rtf"):
        return "an RTF document"
    lowered = stripped.lower()
    if lowered.startswith(("<!doctype html", "<html", "<head", "<body", "<table")):
        return "an HTML document"
    for encoding in ("cp1256", "latin-1"):
        if stripped.startswith(_OLE_MAGIC.decode(encoding)):
            return "an OLE compound file (such as a legacy .xls spreadsheet or .doc document)"
    if stripped.startswith("PK\x03\x04"):
        return "a ZIP-based spreadsheet (such as .xlsx)"
    if stripped.startswith("%PDF-"):
        return "a PDF document"
    if stripped.startswith("\x89PNG\r\n\x1a\n"):
        return "a PNG image"
    if stripped.startswith("\x1f\x8b"):
        return "a gzip-compressed file"
    if stripped.startswith("SQLite format 3"):
        # The header is plain ASCII, so this file otherwise fails
        # as punctuation-delimited with a newline in the message.
        return "a SQLite database file"
    if stripped.startswith("<?xml") or (
        stripped.startswith("<") and re.match(r"<[A-Za-z][\w.-]*(\s|>|/>)", stripped)
    ):
        return "an XML document"
    if _looks_like_yaml(stripped):
        return "a YAML document"
    return None


def _looks_like_yaml(text: str) -> bool:
    """Whether ``text`` opens as YAML rather than a header row.

    A YAML export otherwise fails as space- or colon-delimited,
    sending the clerk to re-save the wrong thing. The opening
    must be a document marker, a ``- key: value`` list item or
    ``key: value`` lines with no comma or semicolon separator in
    the first line, so a colon-delimited header (``code:name``,
    no space after the colon) is still named as a delimiter.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    if lines[0].strip() == "---":
        return True
    key_value = re.compile(r"^-?\s*[A-Za-z_][\w-]*:(\s|$)")
    first = lines[0]
    if "," in first or ";" in first or not key_value.match(first):
        return False
    if first.lstrip().startswith("- "):
        return True
    return any(key_value.match(line) or line[:1] in " \t" for line in lines[1:4])


def parse_import_text(text: str, format: str) -> list[dict[str, Any]]:
    """Parse import text in ``json`` or ``csv`` form into row dicts."""
    return [record for _row_number, record in parse_import_rows(text, format)]


def parse_import_rows(text: str, format: str) -> list[tuple[int, dict[str, Any]]]:
    """Parse import text into ``(row_number, record)`` pairs.

    JSON must be an array of objects, numbered from 1. CSV must start
    with a header row and rows keep their spreadsheet numbers (the
    header is row 1, blank lines still count), so a reported row is
    the row the clerk sees. Duplicate or blank header names and rows
    wider than the header are parse errors. In CSV, columns named
    ``*_cents`` and the meter fields (``meter_hours``,
    ``service_interval_hours``, ``last_service_meter``) are coerced to
    integers when they hold plain integer text; anything else is left
    as text so import can report it as a row error and still commit
    the good rows around it. A semicolon header (Excel in many
    locales) is read with semicolons; a header delimited by tabs,
    pipes, carets, tildes, colons, slashes, backslashes, equals
    signs, asterisks, hashes, at signs, percent signs, plus
    signs, question marks, dollar signs or ampersands is refused
    naming the unsupported delimiter.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("import text is empty", code="bad_import")
    # Spreadsheet and editor exports often carry a UTF-8 byte-order
    # mark; it is encoding noise, not part of the first field name.
    text = text.removeprefix("\ufeff")
    named_file = _named_non_csv_text(text)
    if named_file is not None:
        raise ValidationError(
            f"this file is {named_file}, not CSV or JSON text; "
            "export or save the data as CSV and import it again",
            code="bad_import",
        )
    if format == "json":
        try:
            parsed = json.loads(
                text,
                parse_constant=reject_json_constant,
                object_pairs_hook=object_without_duplicates,
            )
        except (ValueError, RecursionError) as exc:
            # JSONDecodeError, the int-conversion limit on absurdly long
            # digit runs, non-standard constants (NaN, Infinity) and
            # nesting deep enough to exhaust the decoder all mean the
            # text is not usable import.
            raise ValidationError(
                f"import text is not valid JSON: {exc}", code="bad_import"
            ) from exc
        if not isinstance(parsed, list) or not all(isinstance(row, dict) for row in parsed):
            raise ValidationError("JSON import must be an array of objects", code="bad_import")
        if len(parsed) > MAX_IMPORT_ROWS:
            raise ValidationError(
                f"import has more than {MAX_IMPORT_ROWS} rows", code="too_many_rows"
            )
        return list(enumerate(parsed, start=1))
    if format == "csv":
        first_line = text.splitlines()[0] if text.splitlines() else ""
        if first_line.lstrip().startswith("#"):
            raise ValidationError(
                "this file starts with a comment line beginning "
                "with '#'; import reads a header row first — remove "
                "the comment line and import it again",
                code="bad_import",
            )
        # An export delimited by tabs, pipes, carets, tildes,
        # colons, slashes, backslashes, equals signs, asterisks,
        # hashes, at signs, percent signs, plus signs, question
        # marks, dollar signs or ampersands, read as comma CSV,
        # collapses the header into one soup field and fails as
        # unknown_field, never naming
        # the delimiter. When one of those characters outnumbers
        # both supported separators in the header, name the
        # unsupported delimiter instead; the same character
        # inside a quoted name of a comma or semicolon file still
        # lands, because only the header line is counted.
        supported = max(first_line.count(","), first_line.count(";"))
        unsupported = [
            (first_line.count(char), named)
            for char, named in (
                ("\t", "tab-delimited"),
                ("|", "pipe-delimited"),
                ("^", "caret-delimited"),
                ("~", "tilde-delimited"),
                (":", "colon-delimited"),
                ("/", "slash-delimited"),
                ("\\", "backslash-delimited"),
                ("=", "equals-delimited"),
                ("*", "asterisk-delimited"),
                ("#", "hash-delimited"),
                ("@", "at-sign-delimited"),
                ("%", "percent-delimited"),
                ("+", "plus-delimited"),
                ("?", "question-mark-delimited"),
                ("$", "dollar-delimited"),
                ("&", "ampersand-delimited"),
                ("`", "backtick-delimited"),
                ("!", "exclamation-mark-delimited"),
                ("[", "bracket-delimited"),
                ("{", "brace-delimited"),
                ("<", "angle-bracket-delimited"),
                ("\u00a7", "section-sign-delimited (§)"),
                ("\u2022", "bullet-delimited (•)"),
                ("\u00b7", "middle-dot-delimited (·)"),
                ("\uff1b", "fullwidth-semicolon-delimited (\uff1b)"),
                ("\u061b", "Arabic-semicolon-delimited (؛)"),
                ("\u060c", "Arabic-comma-delimited (،)"),
                ("\u00a6", "broken-bar-delimited (¦)"),
                ("\u00f7", "division-sign-delimited (÷)"),
            )
        ]
        count, named = max(unsupported)
        if supported == 0:
            # Any other repeated non-word character in the header
            # is the delimiter before the underscore inside a field
            # name such as credit_limit is blamed for it.
            for char in dict.fromkeys(first_line):
                if char.isalnum() or char in " _-.\"'":
                    continue
                if first_line.count(char) > count:
                    label = unicodedata.name(char, "punctuation").lower()
                    count = first_line.count(char)
                    named = f"{label}-delimited ({char})"
            # Characters that also occur inside ordinary headers
            # (the underscore in credit_limit, spaces around commas)
            # only name the delimiter when no comma or semicolon
            # separates the header at all.
            for char, label in (
                (" ", "space-delimited"),
                ("_", "underscore-delimited"),
                ("-", "hyphen-delimited"),
                (".", "dot-delimited"),
                ('"', "double-quote-delimited"),
                ("'", "single-quote-delimited"),
            ):
                if first_line.count(char) > count:
                    count, named = first_line.count(char), label
        if count > supported:
            raise ValidationError(
                f"this file is {named}; import reads comma- or "
                "semicolon-separated CSV — re-save or export it as "
                "CSV and import it again",
                code="unsupported_delimiter",
            )
        delimiter = ";" if first_line.count(";") > first_line.count(",") else ","
        # A header in one separator with data rows in the other is
        # a mixed file, named as such instead of quoting a whole
        # row as a bad code. A quoted separator inside a name does
        # not outnumber the real one, so it still lands.
        other = "," if delimiter == ";" else ";"
        for line in text.splitlines()[1:]:
            if line.strip() and line.count(other) > line.count(delimiter):
                raise ValidationError(
                    "this file mixes comma and semicolon separators: "
                    f"the header uses {delimiter!r} but a data row "
                    f"uses {other!r}; save the whole file with one "
                    "separator and import it again",
                    code="unsupported_delimiter",
                )
        # Python 3.10's csv reader refuses a whole file holding a
        # NUL byte ("line contains NUL"); 3.11 reads it and the row
        # check names U+0000 in its row. Swap NUL for a private-use
        # character absent from the text, then swap it back in each
        # value so the refusal is the same row error on every
        # version and the good rows around it still land.
        nul_sentinel = ""
        if "\x00" in text:
            for code in range(0xE000, 0xF900):
                if chr(code) not in text:
                    nul_sentinel = chr(code)
                    break
            text = text.replace("\x00", nul_sentinel)
        reader = csv.DictReader(
            io.StringIO(text, newline=""), delimiter=delimiter, restval="", strict=True
        )
        records: list[tuple[int, dict[str, Any]]] = []
        try:
            # Reading the header can itself fail (a field past the csv
            # module's size limit); that is the same typed refusal as
            # a malformed data row.
            header = reader.fieldnames
            if not header or any(not name or not name.strip() for name in header):
                raise ValidationError("CSV import needs a header row", code="bad_import")
            names = [name.strip() for name in header]
            if len(set(names)) != len(names):
                raise ValidationError("CSV header has duplicate column names", code="bad_import")
            for raw in reader:
                row_number = reader.line_num
                if None in raw:
                    raise ValidationError(
                        "CSV row has more values than the header", code="bad_import"
                    )
                if len(records) >= MAX_IMPORT_ROWS:
                    raise ValidationError(
                        f"import has more than {MAX_IMPORT_ROWS} rows", code="too_many_rows"
                    )
                record: dict[str, Any] = {}
                for name, value in zip(names, (raw[key] for key in header), strict=True):
                    if nul_sentinel and isinstance(value, str):
                        value = value.replace(nul_sentinel, "\x00")
                    cleaned = value.strip() if isinstance(value, str) else value
                    if isinstance(cleaned, str):
                        cleaned = unescape_csv_cell(cleaned)
                    if (
                        isinstance(cleaned, str)
                        and (name.endswith("_cents") or name in METER_FIELDS)
                        and INTEGER_TEXT.match(cleaned)
                        and len(cleaned.lstrip("-")) <= 18
                    ):
                        # Longer digit runs stay text: converting them can
                        # hit Python's int limit, and import reports them
                        # as a row error instead of crashing the parse.
                        record[name] = int(cleaned)
                    else:
                        record[name] = cleaned
                records.append((row_number, record))
        except csv.Error as exc:
            if "unexpected end of data" in str(exc):
                raise ValidationError(
                    "import text has an unclosed quoted field: a "
                    "quote opens and never closes before the file "
                    "ends; close it and import it again",
                    code="bad_import",
                ) from exc
            raise ValidationError(
                f"import text is not valid CSV: {exc}", code="bad_import"
            ) from exc
        return records
    # The rejected format is not rendered: it may be an integer with
    # thousands of digits, and formatting it must not crash the refusal.
    raise ValidationError("import format must be 'json' or 'csv'", code="bad_import_format")
