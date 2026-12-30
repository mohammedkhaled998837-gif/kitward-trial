"""Creating a file only its owner can read or write."""

from __future__ import annotations

import os
from contextlib import closing
from pathlib import Path


def create_private_file(path: Path) -> None:
    """Create ``path`` owner-only, tightening a file already there.

    The file is created with mode 0600 before anything writes into
    it. Where the platform has ``os.fchmod`` (POSIX), group and other
    permission bits are also dropped through the open descriptor, so
    a file that raced in with wider permissions is not trusted.
    Windows Python has no ``os.fchmod``; there the creation mode is
    all that can be asked for, and who may open the file is left to
    the containing directory's access controls.
    """
    with closing(os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600), "w")) as created:
        fchmod = getattr(os, "fchmod", None)
        if fchmod is not None:
            fchmod(created.fileno(), os.fstat(created.fileno()).st_mode & 0o700)
