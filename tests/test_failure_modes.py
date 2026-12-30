"""Operational failure modes through the CLI entry point.

These tests cover the failures an operator is most likely to meet while
running Kitward rather than while using its domain rules: a corrupt
database file, files that are missing or contain the wrong JSON shape,
and strict-operator refusals. Every case goes through ``kitward.cli.main``
with ``--json`` and pins the exit status, the stable error code, the
stream the answer arrives on, and the absence of partial writes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kitward.cli import main


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's shell settings out of the failure contract."""
    for name in (
        "KITWARD_REQUIRE_OPERATOR",
        "KITWARD_LOG_LEVEL",
        "KITWARD_LOG_FORMAT",
        "KITWARD_SENTRY_DSN",
    ):
        monkeypatch.delenv(name, raising=False)


def run_json(
    db: Path,
    capsys: pytest.CaptureFixture[str],
    *args: str,
    actor: str = "ops",
) -> tuple[int, Any]:
    """Run one CLI command and decode its single JSON document.

    Success documents belong on stdout and typed errors on stderr. The
    other stream must stay empty in JSON mode, and a failure must never
    leak a traceback in place of the typed error.
    """
    code = main(["--db", str(db), "--actor", actor, "--json", *args])
    captured = capsys.readouterr()
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err
    if code == 0:
        assert captured.err == ""
        return code, json.loads(captured.out)
    assert captured.out == ""
    return code, json.loads(captured.err)


def assert_error(result: tuple[int, Any], exit_status: int, error_code: str) -> None:
    code, document = result
    assert code == exit_status
    assert document["error"] == error_code
    assert document["exit_status"] == exit_status
    assert document["message"]


def initialise(db: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, document = run_json(db, capsys, "init")
    assert code == 0
    assert document["database"] == str(db)
    assert document["integrity"] == "ok"


def depot_codes(db: Path, capsys: pytest.CaptureFixture[str], actor: str = "ops") -> list[str]:
    code, document = run_json(db, capsys, "depot", "list", actor=actor)
    assert code == 0
    return [str(row["code"]) for row in document]


def test_corrupt_database_is_typed_and_left_unchanged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "corrupt.db"
    original = b"this is not a sqlite database at all" * 20
    db.write_bytes(original)

    # Both a read and a write refuse the same way. In particular, the
    # write is not attempted against a file Kitward cannot identify.
    assert_error(run_json(db, capsys, "health"), 2, "db_open")
    assert_error(
        run_json(db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot"),
        2,
        "db_open",
    )
    assert db.read_bytes() == original


def test_corrupt_restore_source_never_replaces_destination(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "live.db"
    source = tmp_path / "corrupt-backup.db"
    destination = tmp_path / "recovered.db"
    absent_destination = tmp_path / "absent-recovered.db"
    source.write_bytes(b"not a backup" * 32)
    destination.write_bytes(b"previous recovery point")

    assert_error(
        run_json(db, capsys, "restore", str(source), str(destination), "--overwrite"),
        2,
        "bad_backup",
    )
    assert destination.read_bytes() == b"previous recovery point"

    assert_error(
        run_json(db, capsys, "restore", str(source), str(absent_destination)),
        2,
        "bad_backup",
    )
    assert not absent_destination.exists()


def test_missing_files_are_typed_and_write_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    missing_import = tmp_path / "missing-depots.json"
    missing_calendar = tmp_path / "missing-calendar.json"
    missing_backup = tmp_path / "missing-backup.db"
    recovered = tmp_path / "recovered.db"

    assert_error(
        run_json(db, capsys, "import", "depots", str(missing_import)),
        2,
        "bad_file",
    )
    assert_error(
        run_json(db, capsys, "seasonal", "validate", "--calendar-file", str(missing_calendar)),
        2,
        "bad_file",
    )
    assert_error(
        run_json(db, capsys, "restore", str(missing_backup), str(recovered)),
        2,
        "bad_backup",
    )

    assert depot_codes(db, capsys) == []
    assert not recovered.exists()


def test_backup_refuses_existing_and_directory_destinations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    destination = tmp_path / "backup.db"
    destination.write_bytes(b"previous recovery point")

    assert_error(run_json(db, capsys, "backup", str(destination)), 2, "backup_exists")
    assert destination.read_bytes() == b"previous recovery point"

    assert_error(run_json(db, capsys, "backup", str(tmp_path)), 2, "bad_destination")


@pytest.mark.parametrize(
    ("contents", "error_code"),
    [
        ("{not json", "bad_file"),
        ("[]", "bad_file"),
        (
            json.dumps(
                {
                    "seasons": [
                        {
                            "name": "peak",
                            "starts_on": "2026-07-01",
                            "ends_on": "2026-08-01",
                            "percent": 25,
                        },
                        {
                            "name": "festival",
                            "starts_on": "2026-07-15",
                            "ends_on": "2026-08-15",
                            "percent": 10,
                        },
                    ]
                }
            ),
            "seasonal_overlap",
        ),
    ],
)
def test_bad_json_mapping_file_is_refused_before_use(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    contents: str,
    error_code: str,
) -> None:
    """Syntax, top-level shape and meaning are three distinct failures.

    A mapping file must contain one JSON object. A syntactically valid
    object can still be unusable, and its domain error code (here an
    overlapping seasonal calendar) is preserved instead of being
    flattened into a generic file error.
    """
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    calendar = tmp_path / "calendar.json"
    calendar.write_text(contents, encoding="utf-8")

    assert_error(
        run_json(db, capsys, "seasonal", "validate", "--calendar-file", str(calendar)),
        2,
        error_code,
    )
    assert depot_codes(db, capsys) == []


def test_corrected_json_mapping_file_can_be_retried(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    calendar = tmp_path / "calendar.json"
    calendar.write_text("[]", encoding="utf-8")
    assert_error(
        run_json(db, capsys, "seasonal", "validate", "--calendar-file", str(calendar)),
        2,
        "bad_file",
    )

    calendar.write_text(
        json.dumps(
            {
                "seasons": [
                    {
                        "name": "peak",
                        "starts_on": "2026-07-01",
                        "ends_on": "2026-08-01",
                        "percent": 25,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    code, document = run_json(db, capsys, "seasonal", "validate", "--calendar-file", str(calendar))
    assert code == 0
    assert document["seasons"][0]["name"] == "peak"
    assert document["seasons"][0]["percent"] == 25


def test_bad_import_json_is_typed_and_imports_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    import_file = tmp_path / "depots.json"
    import_file.write_text('{"code": "MAIN"}', encoding="utf-8")

    # Imports are the opposite shape from mapping files: an array of
    # row objects, not one object.
    assert_error(run_json(db, capsys, "import", "depots", str(import_file)), 2, "bad_import")
    assert depot_codes(db, capsys) == []


def test_strict_mode_typo_does_not_silently_disable_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = tmp_path / "kitward.db"
    initialise(db, capsys)
    code, _ = run_json(db, capsys, "depot", "add", "--code", "MAIN", "--name", "Main depot")
    assert code == 0

    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "sometimes")
    assert_error(
        run_json(db, capsys, "depot", "add", "--code", "EAST", "--name", "East depot"),
        2,
        "bad_require_operator",
    )

    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "0")
    assert depot_codes(db, capsys) == ["MAIN"]


def test_strict_mode_refusals_write_and_extract_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    db = tmp_path / "kitward.db"
    backup = tmp_path / "backup.db"
    recovered = tmp_path / "recovered.db"
    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "1")

    initialise(db, capsys)
    code, _ = run_json(
        db,
        capsys,
        "operator",
        "create",
        "--code",
        "ADA",
        "--name",
        "Ada",
        "--role",
        "admin",
        actor="local",
    )
    assert code == 0
    for operator_code, name, role in (
        ("OLI", "Oli", "operator"),
        ("VIC", "Vic", "viewer"),
    ):
        code, _ = run_json(
            db,
            capsys,
            "operator",
            "create",
            "--code",
            operator_code,
            "--name",
            name,
            "--role",
            role,
            actor="ADA",
        )
        assert code == 0
    code, _ = run_json(
        db,
        capsys,
        "depot",
        "add",
        "--code",
        "MAIN",
        "--name",
        "Main depot",
        actor="ADA",
    )
    assert code == 0

    # Strict mode has no anonymous reads, and a viewer may neither
    # change records nor extract the database through export/backup.
    assert_error(run_json(db, capsys, "depot", "list", actor="NOBODY"), 1, "operator_unknown")
    assert_error(
        run_json(
            db,
            capsys,
            "depot",
            "add",
            "--code",
            "EAST",
            "--name",
            "East depot",
            actor="VIC",
        ),
        1,
        "operator_readonly",
    )
    assert_error(run_json(db, capsys, "export", "depots", actor="VIC"), 1, "operator_readonly")
    assert_error(
        run_json(db, capsys, "backup", str(backup), actor="VIC"),
        1,
        "operator_readonly",
    )
    assert not backup.exists()
    assert depot_codes(db, capsys, actor="VIC") == ["MAIN"]

    # An operator may do day-to-day work but cannot restore; only an
    # active admin named inside the backup may do that.
    code, _ = run_json(db, capsys, "backup", str(backup), actor="ADA")
    assert code == 0
    assert_error(
        run_json(db, capsys, "restore", str(backup), str(recovered), actor="OLI"),
        1,
        "operator_forbidden",
    )
    assert not recovered.exists()

    # In strict mode the restore source is opened read-only for the
    # operator check before restore validation, so a missing source is
    # reported as db_open rather than the non-strict bad_backup.
    missing = tmp_path / "missing-backup.db"
    assert_error(
        run_json(db, capsys, "restore", str(missing), str(recovered), actor="ADA"),
        2,
        "db_open",
    )
    assert not recovered.exists()
