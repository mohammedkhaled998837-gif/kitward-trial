"""Backup and restore.

Backup and restore copy through the SQLite backup API into a temporary
owner-only file in the destination directory, verify the copy, and only
then publish it, so a failed copy never leaves a half-written database
where a good one was expected.
"""

from __future__ import annotations

import contextlib
import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from kitward.errors import EnvironmentError_
from kitward.store import MIGRATIONS, Store


def _checked_path(value: str | Path, *, code: str) -> Path:
    """A caller-supplied path, refused typed when it is not path-like text.

    A path object whose ``__fspath__`` breaks its contract (returning a
    non-text value) and text carrying a null byte are refused here too:
    both would otherwise surface as raw ``TypeError``/``ValueError``
    from the first filesystem call that touches the path.
    """
    text: str | None = None
    if isinstance(value, str):
        text = value
    elif isinstance(value, os.PathLike):
        try:
            fspath = os.fspath(value)
        except TypeError:
            fspath = None
        if isinstance(fspath, str):
            text = fspath
    if text is None:
        raise EnvironmentError_("path must be text or a path object", code=code)
    if "\0" in text:
        raise EnvironmentError_("path must not contain a null byte", code=code)
    return Path(text)


def _checked_overwrite(value: bool) -> bool:
    """Overwrite is an exact bool; a truthy string must not replace a file."""
    if not isinstance(value, bool):
        raise EnvironmentError_("overwrite must be true or false", code="bad_destination")
    return value


def _publish_copy(
    source: sqlite3.Connection,
    destination: Path,
    *,
    overwrite: bool,
    exists_code: str,
) -> int:
    """Copy a database to ``destination`` via a verified temporary file."""
    if destination.exists() and destination.is_dir():
        raise EnvironmentError_(f"destination {destination} is a directory", code="bad_destination")
    if destination.exists() and not overwrite:
        raise EnvironmentError_(f"destination {destination} already exists", code=exists_code)
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        os.close(descriptor)
    except OSError as exc:
        raise EnvironmentError_(
            f"cannot create destination {destination}: {exc}", code="bad_destination"
        ) from exc
    temp = Path(temp_name)
    try:
        os.chmod(temp, 0o600)
        copy = sqlite3.connect(str(temp))
        try:
            source.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
        finally:
            copy.close()
        _verify_copy(temp)
        # O_RDWR, not O_RDONLY: Windows refuses fsync on a read-only
        # handle (Errno 9), which broke backup and restore outright.
        descriptor = os.open(temp, os.O_RDWR)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        # Measure before publishing: nothing fallible runs after the
        # copy is in place, so a published file is never reported as a
        # failure. The temporary file is already owner-only, and link
        # and replace both carry that mode to the destination.
        size = temp.stat().st_size
        if overwrite:
            os.replace(temp, destination)
        else:
            try:
                os.link(temp, destination)
            except FileExistsError as exc:
                raise EnvironmentError_(
                    f"destination {destination} already exists", code=exists_code
                ) from exc
        return size
    except EnvironmentError_:
        raise
    except (OSError, sqlite3.Error) as exc:
        raise EnvironmentError_(
            f"cannot write database copy to {destination}: {exc}", code="copy_failed"
        ) from exc
    finally:
        for leftover in (temp, Path(f"{temp}-wal"), Path(f"{temp}-shm"), Path(f"{temp}-journal")):
            # Cleanup must never mask the outcome, least of all a copy
            # that was already published successfully.
            with contextlib.suppress(OSError):
                leftover.unlink(missing_ok=True)


def _verify_copy(path: Path) -> None:
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        # integrity_check does not report foreign-key violations.
        violations = connection.execute("PRAGMA foreign_key_check").fetchall()
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"database copy failed verification: {exc}", code="bad_backup"
        ) from exc
    finally:
        connection.close()
    if rows != ["ok"]:
        raise EnvironmentError_(
            f"database copy failed integrity check: {'; '.join(rows[:3])}", code="bad_backup"
        )
    if violations:
        raise EnvironmentError_("database copy has foreign-key violations", code="bad_backup")


def _schema_shape(
    connection: sqlite3.Connection,
) -> tuple[set[tuple[str, str, str, str]], dict[str, tuple[tuple[Any, ...], ...]]]:
    """The objects and table columns a database carries.

    Internal SQLite objects (autoindexes, the sequence table) are
    excluded; everything else, including triggers and views, is part
    of the shape a genuine Kitward database must match exactly. Each
    object's defining SQL is part of the shape: the same table and
    column names with weakened checks, dropped foreign keys or a
    unique index redefined as a plain one is not the claimed schema.
    """
    objects = {
        # Whitespace in the stored definition is formatting, not schema:
        # a table created by an older one-line statement and the same
        # table created by a formatted migration are the same shape.
        (
            str(row[0]),
            str(row[1]),
            str(row[2]),
            re.sub(r"\s*([(),])\s*", r"\1", " ".join(str(row[3]).split())),
        )
        for row in connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        )
    }
    columns: dict[str, tuple[tuple[Any, ...], ...]] = {}
    for object_type, name, _table, _sql in objects:
        if object_type != "table":
            continue
        quoted = name.replace("'", "''")
        columns[name] = tuple(
            (row[1], row[2], row[3], row[4], row[5])
            for row in connection.execute(f"PRAGMA table_info('{quoted}')")
        )
    return objects, columns


def _expected_schema_shape(
    version: int,
) -> tuple[set[tuple[str, str, str, str]], dict[str, tuple[tuple[Any, ...], ...]]]:
    """The schema shape the migrations up to ``version`` create.

    Built by applying the migration scripts to a throwaway in-memory
    database, so the expectation can never drift from the scripts.
    """
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        for migration_version, script in MIGRATIONS:
            if migration_version <= version:
                connection.executescript(script)
        return _schema_shape(connection)
    finally:
        connection.close()


def backup_database(
    store: Store, destination: str | Path, overwrite: bool = False
) -> dict[str, Any]:
    """Write a verified owner-only backup of the open database.

    Refuses to replace an existing file unless ``overwrite`` is set, and
    refuses to back up onto the live database file or one of its SQLite
    sidecars (``-wal``/``-shm``/``-journal``), whose replacement would
    corrupt the open database. The copy is integrity-checked before it
    is published at ``destination``.
    """
    target = _checked_path(destination, code="bad_destination")
    replace = _checked_overwrite(overwrite)
    if str(store.path) != ":memory:":
        live = store.path.resolve()
        guarded = {live, *(Path(f"{live}{suffix}") for suffix in ("-wal", "-shm", "-journal"))}
        if target.resolve() in guarded:
            raise EnvironmentError_(
                "backup destination is the live database file or one of its sidecars",
                code="bad_destination",
            )
    size = _publish_copy(store.connection, target, overwrite=replace, exists_code="backup_exists")
    return {"path": str(target), "bytes": size}


def restore_database(
    source: str | Path, destination: str | Path, overwrite: bool = False
) -> dict[str, Any]:
    """Restore a backup to ``destination`` after validating it.

    The source must pass ``integrity_check``, carry a ``schema_migrations``
    table, and be at a schema version this Kitward knows; anything else is
    refused with code ``bad_backup`` before the destination is touched.
    The restored file is owner-only, and an existing destination is only
    replaced when ``overwrite`` is set.
    """
    source_path = _checked_path(source, code="bad_backup")
    target = _checked_path(destination, code="bad_destination")
    replace = _checked_overwrite(overwrite)
    if source_path.resolve() == target.resolve():
        raise EnvironmentError_(
            "restore source and destination are the same file", code="bad_destination"
        )
    if not source_path.is_file():
        raise EnvironmentError_(f"backup {source_path} does not exist", code="bad_backup")
    known_version = max(version for version, _ in MIGRATIONS)
    try:
        connection = sqlite3.connect(f"{source_path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise EnvironmentError_(
            f"cannot open backup {source_path}: {exc}", code="bad_backup"
        ) from exc
    try:
        try:
            integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
            if integrity != ["ok"]:
                raise EnvironmentError_(
                    f"backup {source_path} failed integrity check", code="bad_backup"
                )
            has_migrations = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
            ).fetchone()
            if has_migrations is None:
                raise EnvironmentError_(
                    f"backup {source_path} has no schema_migrations table",
                    code="bad_backup",
                )
            applied = [
                row[0] for row in connection.execute("SELECT version FROM schema_migrations")
            ]
            version = (
                max(applied) if applied and all(isinstance(item, int) for item in applied) else None
            )
            if not isinstance(version, int) or version < 1 or version > known_version:
                raise EnvironmentError_(
                    f"backup {source_path} schema version {version!r} is not supported "
                    f"(known up to {known_version})",
                    code="bad_backup",
                )
            if sorted(applied) != list(range(1, version + 1)):
                raise EnvironmentError_(
                    f"backup {source_path} migration sequence has a gap",
                    code="bad_backup",
                )
            # A version claim without exactly the schema that version
            # creates is not a Kitward database: tables with the wrong
            # columns would publish a file that fails on first use, and
            # extra objects such as triggers would run code the
            # operator never installed. Object names are not rendered;
            # a hostile file could make them arbitrarily long.
            if _schema_shape(connection) != _expected_schema_shape(version):
                raise EnvironmentError_(
                    f"backup {source_path} schema does not match schema version {version}",
                    code="bad_backup",
                )
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                raise EnvironmentError_(
                    f"backup {source_path} has foreign-key violations",
                    code="bad_backup",
                )
        except sqlite3.Error as exc:
            raise EnvironmentError_(
                f"backup {source_path} is not a readable database: {exc}", code="bad_backup"
            ) from exc
        size = _publish_copy(
            connection, target, overwrite=replace, exists_code="destination_exists"
        )
    finally:
        connection.close()
    return {"path": str(target), "bytes": size, "schema_version": version}
