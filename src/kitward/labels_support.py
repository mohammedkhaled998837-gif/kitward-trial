"""Fixed-width rendering primitives for printable label documents."""

from __future__ import annotations

import textwrap

from kitward.errors import ValidationError
from kitward.validation import require_int

MIN_LABEL_WIDTH = 30
MIN_SHEET_WIDTH = 48
MAX_WIDTH = 120
FIELD_LABEL_WIDTH = 10


def checked_width(width: int, *, minimum: int) -> int:
    return require_int(width, field="width", minimum=minimum, maximum=MAX_WIDTH)


def stored_text(value: object, field: str) -> str:
    """Stored text, or a typed refusal when the column holds another type."""
    if not isinstance(value, str):
        raise ValidationError(
            f"stored {field} value cannot be printed; the database holds a value of the wrong type",
            code="label_record_corrupt",
        )
    return value


def stored_int(value: object, field: str) -> int:
    """Stored integer, never a truncated float or a parsed string."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"stored {field} value cannot be printed; the database holds a value of the wrong type",
            code="label_record_corrupt",
        )
    return value


def clean(value: object, field: str = "text") -> str:
    """Flatten stored text to one printable line."""
    text = "".join(char if char.isprintable() else " " for char in stored_text(value, field))
    return " ".join(text.split())


def wrap(text: str, width: int, *, indent: str = "") -> list[str]:
    return textwrap.wrap(
        text,
        width=width,
        initial_indent=indent,
        subsequent_indent=indent,
        break_long_words=True,
        break_on_hyphens=False,
    ) or [indent.rstrip()]


def field(label: str, value: str, width: int) -> list[str]:
    """One ``Label: value`` row, wrapped with values kept in one column."""
    prefix = f"{label:<{FIELD_LABEL_WIDTH}}"
    wrapped = textwrap.wrap(
        value,
        width=width,
        initial_indent=prefix,
        subsequent_indent=" " * FIELD_LABEL_WIDTH,
        break_long_words=True,
        break_on_hyphens=False,
    )
    return wrapped or [prefix.rstrip()]


def signature_lines(label: str, when_label: str, width: int) -> list[str]:
    """A signature row; narrow sheets put the date on its own line."""
    if width >= 64:
        blanks = width - len(label) - len(when_label) - 18
        return [f"{label} {'_' * blanks}  {when_label} {'_' * 14}"]
    return [f"{label} {'_' * (width - len(label) - 1)}", f"  {when_label} {'_' * 14}"]


def checklist_item(code: str, code_width: int, detail: str, width: int) -> list[str]:
    prefix = f"[ ] {code:<{code_width}}  "
    # The aligned detail column needs room to read in. A long code (the
    # register allows 64 characters) on a narrow sheet would push the
    # prefix past the width and wrap the detail a character at a time,
    # so the code takes its own wrapped lines and the detail follows
    # indented underneath, still inside the sheet width.
    if len(prefix) + 16 > width:
        lines = textwrap.wrap(
            code,
            width=width,
            initial_indent="[ ] ",
            subsequent_indent="    ",
            break_long_words=True,
            break_on_hyphens=False,
        )
        lines.extend(wrap(detail, width, indent="    "))
        return lines
    return textwrap.wrap(
        detail,
        width=width,
        initial_indent=prefix,
        subsequent_indent=" " * len(prefix),
        break_long_words=True,
        break_on_hyphens=False,
    )
