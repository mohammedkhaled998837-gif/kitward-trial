"""One CSV row, written the same way by every caller.

Neutral ground between the domain modules that produce CSV text
(invoice rendering, table export) and the CLI renderer: neither side
imports the other to share this.
"""

from __future__ import annotations

import csv
import io
from typing import Any


def write_csv_row(buffer: io.StringIO, cells: list[Any]) -> None:
    """One CSV row, identical on every supported Python.

    Python 3.10's csv writer refuses a field holding a carriage
    return or NUL under QUOTE_MINIMAL with a "\\n" terminator
    ("need to escape, but no escapechar set"); 3.11 quotes it.
    Quoting every field of such a row reads back exactly the same
    cells on every version, so only those rows change shape.
    """
    if any(isinstance(c, str) and ("\r" in c or "\x00" in c) for c in cells):
        # Written by hand, quoting every field and doubling quotes:
        # exactly what 3.11's writer emits for such a row.
        buffer.write(",".join('"' + str(c).replace('"', '""') + '"' for c in cells) + "\n")
    else:
        csv.writer(buffer, lineterminator="\n").writerow(cells)
