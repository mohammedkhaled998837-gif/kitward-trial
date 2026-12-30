"""Formatting only. Derivations live in the domain modules, never here.

Three shapes of output, one per audience:

- ``render_text`` / ``render_table``: for a person at a terminal. Money
  is shown as a decimal, booleans as yes/no, missing values as ``-``.
- ``render_json``: for another program; values keep their types.
- ``render_csv``: for a spreadsheet. Values stay machine-readable
  (``true``/``false``, empty for missing, nested values as JSON), and a
  ``*_cents`` column keeps its exact integer cents with a decimal
  companion column beside it, so an import never has to re-derive one
  from the other.
"""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from kitward.errors import ValidationError
from kitward.money import format_money


def write_csv_row(buffer: io.StringIO, cells: list[Any]) -> None:
    """One CSV row, identical on every supported Python.

    Python 3.10's csv writer refuses a field holding a carriage
    return or NUL under QUOTE_MINIMAL with a "\n" terminator
    ("need to escape, but no escapechar set"); 3.11 quotes it.
    Quoting every field of such a row reads back exactly the same
    cells on every version, so only those rows change shape.
    """
    if any(isinstance(c, str) and ("\r" in c or "\x00" in c) for c in cells):
        # Written by hand, quoting every field and doubling quotes:
        # exactly what 3.11's writer emits for such a row.
        buffer.write(
            ",".join('"' + str(c).replace('"', '""') + '"' for c in cells) + "\n"
        )
    else:
        csv.writer(buffer, lineterminator="\n").writerow(cells)


def _display(key: str, value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if key.endswith("_cents") and isinstance(value, int):
        return format_money(value)
    if isinstance(value, list):
        return ", ".join(_display(key, item) for item in value) if value else "-"
    if isinstance(value, dict):
        return "; ".join(f"{inner}={_display(inner, item)}" for inner, item in value.items())
    return str(value)


def render_text(result: Any) -> str:
    """Render a domain result as readable text: rows, then key/value lines."""
    if isinstance(result, list):
        if not result:
            return "(none)"
        lines: list[str] = []
        for row in result:
            if isinstance(row, dict):
                lines.append(
                    "  ".join(f"{key}={_display(key, value)}" for key, value in row.items())
                )
            else:
                lines.append(_display("", row))
        return "\n".join(lines)
    if isinstance(result, dict):
        lines = []
        for key, value in result.items():
            if isinstance(value, list) and value and isinstance(value[0], dict):
                lines.append(f"{key}:")
                lines.extend(f"  {line}" for line in render_text(value).splitlines())
            else:
                lines.append(f"{key}: {_display(key, value)}")
        return "\n".join(lines)
    return _display("", result)


def render_json(result: Any) -> str:
    return json.dumps(result, indent=2, sort_keys=True, default=str)


def _checked_rows(result: Any, shape: str) -> list[dict[str, Any]]:
    """Return ``result`` as a list of row dicts, or refuse it typed.

    CSV and table output are defined for list results only. Anything
    else (a single record dict, a scalar, a list of scalars) has no
    honest tabular shape, so it is refused rather than guessed at.
    """
    if not isinstance(result, list):
        raise ValidationError(
            f"{shape} output needs a list of rows, got {type(result).__name__}",
            code="bad_render_input",
        )
    for row in result:
        if not isinstance(row, dict):
            raise ValidationError(
                f"{shape} output needs rows that are records, got a {type(row).__name__} row",
                code="bad_render_input",
            )
        for key in row:
            if not isinstance(key, str):
                raise ValidationError(
                    f"{shape} output needs text column names, got {key!r}",
                    code="bad_render_input",
                )
    return result


def _columns(rows: list[dict[str, Any]]) -> list[str]:
    """Column names in first-seen order across all rows."""
    columns: list[str] = []
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return columns


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, sort_keys=True, default=str, ensure_ascii=False)
    if isinstance(value, str) and value:
        # Neutralise spreadsheet formula injection, as in transfer_io.
        stripped = value.lstrip(" \t\r\n")
        if value[0] in "\t\r" or (stripped and stripped[0] in "=+-@"):
            return "'" + value
    return str(value)


def render_csv(result: Any) -> str:
    """Render a list of records as CSV with a header row.

    Columns follow first-seen key order across the rows; a key missing
    from a row leaves that cell empty. Each ``*_cents`` column that
    holds integer cents gains a decimal companion column immediately
    after it, named by dropping the suffix (``total_cents`` gains
    ``total``); if that name is already a column, the companion is
    named ``<key>_amount`` instead. The cents column itself keeps the
    exact integer. Nested dicts and lists are JSON-encoded in their
    cell; ``None`` is empty and booleans are ``true``/``false``.

    An empty list renders as an empty string: with no rows there are
    no columns to name. The output ends with a newline.
    """
    rows = _checked_rows(result, "CSV")
    if not rows:
        return ""
    columns = _columns(rows)
    companions: dict[str, str] = {}
    for column in columns:
        if not column.endswith("_cents"):
            continue
        if not any(
            isinstance(row.get(column), int) and not isinstance(row.get(column), bool)
            for row in rows
        ):
            continue
        base = column[: -len("_cents")]
        companions[column] = base if base not in columns else f"{column}_amount"
    header: list[str] = []
    for column in columns:
        header.append(column)
        if column in companions:
            header.append(companions[column])
    buffer = io.StringIO()
    write_csv_row(buffer, header)
    for row in rows:
        cells: list[str] = []
        for column in columns:
            value = row.get(column)
            cells.append(_csv_cell(value))
            if column in companions:
                if isinstance(value, int) and not isinstance(value, bool):
                    cells.append(format_money(value))
                else:
                    cells.append("")
        write_csv_row(buffer, cells)
    return buffer.getvalue()


def _table_cell(key: str, value: Any, max_width: int) -> str:
    text = _display(key, value).replace("\r", " ").replace("\n", " ")
    if len(text) > max_width:
        text = text[: max_width - 1] + "…"
    return text


def render_table(result: Any, max_width: int = 40) -> str:
    """Render a list of records as an aligned text table.

    Columns follow first-seen key order. A column whose present values
    are all numbers (integer cents included, shown as decimals) is
    right-aligned; every other column is left-aligned, headers
    included. Cells use the same display rules as ``render_text``,
    with embedded newlines flattened to spaces and any cell longer
    than ``max_width`` truncated with an ellipsis, so one row always
    occupies one line. An empty list renders as ``(none)``, matching
    ``render_text``. Widths count characters, so double-width
    characters can still push a column out of alignment.
    """
    if isinstance(max_width, bool) or not isinstance(max_width, int) or max_width < 4:
        raise ValidationError(
            f"max_width must be a whole number of at least 4, got {max_width!r}",
            code="bad_render_input",
        )
    rows = _checked_rows(result, "table")
    if not rows:
        return "(none)"
    columns = _columns(rows)
    numeric = {
        column: any(column in row and row[column] is not None for row in rows)
        and all(
            isinstance(row[column], (int, float)) and not isinstance(row[column], bool)
            for row in rows
            if column in row and row[column] is not None
        )
        for column in columns
    }
    headers = [_table_cell(column, column, max_width) for column in columns]
    body = [[_table_cell(column, row.get(column), max_width) for column in columns] for row in rows]
    widths = [
        max(len(headers[index]), *(len(row[index]) for row in body))
        for index in range(len(columns))
    ]

    def line(cells: list[str]) -> str:
        padded = [
            cell.rjust(widths[index]) if numeric[columns[index]] else cell.ljust(widths[index])
            for index, cell in enumerate(cells)
        ]
        return "  ".join(padded).rstrip()

    lines = [line(headers), "  ".join("-" * width for width in widths)]
    lines.extend(line(row) for row in body)
    return "\n".join(lines)
