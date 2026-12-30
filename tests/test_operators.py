from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from conftest import Capsys, audit_actions, raises_code
from kitward import operators
from kitward.cli import main
from kitward.errors import ConflictError, KitwardError, NotFoundError, StateError, ValidationError
from kitward.store import Store

STRICT = {"KITWARD_REQUIRE_OPERATOR": "1"}
OFF = {"KITWARD_REQUIRE_OPERATOR": "0"}


def seed_people(store: Store) -> None:
    operators.create_operator(store, "setup", "ADA", "Ada Admin", role="admin")
    operators.create_operator(store, "ADA", "OLI", "Oli Operator")
    operators.create_operator(store, "ADA", "VIC", "Vic Viewer", role="viewer")


# -- migration and registry -------------------------------------------------


def test_migration_seven_creates_operators_table(store: Store) -> None:
    versions = {
        int(row["version"]) for row in store.fetch_all("SELECT version FROM schema_migrations")
    }
    assert 7 in versions
    columns = {str(row["name"]) for row in store.fetch_all("PRAGMA table_info(operators)")}
    assert columns == {"id", "code", "name", "role", "active", "created_at"}


def test_operator_table_constraints(store: Store) -> None:
    store.connection.execute(
        "INSERT INTO operators(code, name, role, active, created_at) "
        "VALUES ('ADA', 'Ada', 'admin', 1, '2026-01-01T00:00:00Z')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO operators(code, name, role, active, created_at) "
            "VALUES ('ADA', 'Again', 'admin', 1, '2026-01-01T00:00:00Z')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO operators(code, name, role, active, created_at) "
            "VALUES ('BOB', 'Bob', 'superuser', 1, '2026-01-01T00:00:00Z')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        store.connection.execute(
            "INSERT INTO operators(code, name, role, active, created_at) "
            "VALUES ('BOB', 'Bob', 'viewer', 2, '2026-01-01T00:00:00Z')"
        )


def test_create_get_and_list_operators(store: Store) -> None:
    created = operators.create_operator(store, "setup", "ADA", "Ada Admin", role="admin")
    assert created["code"] == "ADA"
    assert created["name"] == "Ada Admin"
    assert created["role"] == "admin"
    assert created["active"] == 1
    assert str(created["created_at"]).endswith("Z")
    defaulted = operators.create_operator(store, "ADA", "OLI", "Oli Operator")
    assert defaulted["role"] == "operator"
    assert operators.get_operator(store, "ADA") == created
    assert [row["code"] for row in operators.list_operators(store)] == ["ADA", "OLI"]
    assert audit_actions(store, "operator", int(created["id"])) == ["operator.create"]


def test_create_operator_refusals_write_nothing(store: Store) -> None:
    seed_people(store)
    cases: list[tuple[tuple[str, str, str], dict[str, str], type[KitwardError], str]] = [
        (("ADA", "ADA", "Duplicate"), {}, ConflictError, "duplicate_code"),
        (("ADA", "NEW", "New Person"), {"role": "superuser"}, ValidationError, "bad_choice"),
        (("ADA", "bad code!", "New Person"), {}, ValidationError, "bad_code"),
        (("ADA", "NEW", "  "), {}, ValidationError, "blank"),
        ((" ", "NEW", "New Person"), {}, ValidationError, "blank"),
    ]
    for args, kwargs, error_type, code in cases:
        with raises_code(error_type, code):
            operators.create_operator(store, *args, **kwargs)
    assert [row["code"] for row in operators.list_operators(store)] == ["ADA", "OLI", "VIC"]


def test_get_unknown_operator_is_typed(store: Store) -> None:
    with raises_code(NotFoundError, "operator_not_found", exit_status=1):
        operators.get_operator(store, "NOBODY")


def test_deactivate_is_idempotent_and_audited_once(store: Store) -> None:
    seed_people(store)
    gone = operators.deactivate_operator(store, "ADA", "VIC")
    assert gone["active"] == 0
    assert [row["code"] for row in operators.list_operators(store)] == ["ADA", "OLI"]
    assert [row["code"] for row in operators.list_operators(store, include_inactive=True)] == [
        "ADA",
        "OLI",
        "VIC",
    ]
    again = operators.deactivate_operator(store, "ADA", "VIC")
    assert again == gone
    assert audit_actions(store, "operator", int(gone["id"])) == [
        "operator.create",
        "operator.deactivate",
    ]


def test_deactivate_unknown_operator_is_typed(store: Store) -> None:
    with raises_code(NotFoundError, "operator_not_found"):
        operators.deactivate_operator(store, "ADA", "NOBODY")


def test_last_active_admin_cannot_be_deactivated(store: Store) -> None:
    seed_people(store)
    with raises_code(ConflictError, "last_admin"):
        operators.deactivate_operator(store, "ADA", "ADA")
    assert operators.get_operator(store, "ADA")["active"] == 1
    operators.create_operator(store, "ADA", "BEA", "Bea Admin", role="admin")
    assert operators.deactivate_operator(store, "BEA", "ADA")["active"] == 0
    # BEA is now the last active admin, so the guard follows her.
    with raises_code(ConflictError, "last_admin"):
        operators.deactivate_operator(store, "BEA", "BEA")


# -- require_operator --------------------------------------------------------


def test_require_operator_accepts_admin_and_operator_writes(store: Store) -> None:
    seed_people(store)
    assert operators.require_operator(store, "ADA")["role"] == "admin"
    assert operators.require_operator(store, "OLI")["role"] == "operator"
    assert operators.require_operator(store, "ADA", admin=True)["code"] == "ADA"


def test_require_operator_viewer_reads_but_never_writes(store: Store) -> None:
    seed_people(store)
    assert operators.require_operator(store, "VIC", write=False)["role"] == "viewer"
    with raises_code(StateError, "operator_readonly", exit_status=1):
        operators.require_operator(store, "VIC")


def test_require_operator_unknown_and_inactive(store: Store) -> None:
    seed_people(store)
    with raises_code(NotFoundError, "operator_unknown"):
        operators.require_operator(store, "NOBODY", write=False)
    # Matching is exact: a differently-cased actor is a different actor.
    with raises_code(NotFoundError, "operator_unknown"):
        operators.require_operator(store, "ada")
    operators.deactivate_operator(store, "ADA", "OLI")
    with raises_code(StateError, "operator_inactive"):
        operators.require_operator(store, "OLI", write=False)


def test_require_operator_admin_gate(store: Store) -> None:
    seed_people(store)
    for actor in ("OLI", "VIC"):
        with raises_code(StateError, "operator_forbidden"):
            operators.require_operator(store, actor, admin=True)


def test_require_operator_blank_actor_is_validation(store: Store) -> None:
    with raises_code(ValidationError, "blank", exit_status=2):
        operators.require_operator(store, "  ")


# -- strict mode switch ------------------------------------------------------


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " 1 "])
def test_strict_mode_truthy_values(value: str) -> None:
    assert operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value}) is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_strict_mode_falsy_values(value: str) -> None:
    assert operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value}) is False


def test_strict_mode_unset_is_off() -> None:
    assert operators.strict_mode_enabled({}) is False


def test_strict_mode_garbage_value_is_refused() -> None:
    with raises_code(ValidationError, "bad_require_operator", exit_status=2):
        operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": "sometimes"})


# -- CLI access classification ------------------------------------------------


def test_check_cli_access_off_means_no_enforcement(store: Store) -> None:
    # No operators registered at all, and still nothing is refused.
    assert operators.check_cli_access(store, "nobody", "depot", "add", environ=OFF) is None
    assert operators.check_cli_access(store, "nobody", "restore", environ={}) is None


def test_check_cli_access_unknown_actor_refused_read_and_write(store: Store) -> None:
    seed_people(store)
    for command, action in [("depot", "list"), ("depot", "add"), ("report", "revenue")]:
        with raises_code(NotFoundError, "operator_unknown"):
            operators.check_cli_access(store, "NOBODY", command, action, environ=STRICT)


def test_check_cli_access_viewer_reads_only(store: Store) -> None:
    seed_people(store)
    reads = [
        ("depot", "list"),
        ("asset", "show"),
        ("reservation", "quote"),
        ("report", "aging"),
        ("invoice", "text"),
        ("claim", "summary"),
        ("operator", "list"),
        ("audit", "list"),
        ("health", None),
        ("doctor", None),
        ("availability", None),
    ]
    for command, action in reads:
        row = operators.check_cli_access(store, "VIC", command, action, environ=STRICT)
        assert row is not None and row["code"] == "VIC", (command, action)
    writes = [
        ("depot", "add"),
        ("reservation", "confirm"),
        ("rental", "pay"),
        ("notification", "read"),
        ("waitlist", "promote"),
        ("service-plan", "generate"),
        ("export", None),
        ("backup", None),
        ("import", None),
    ]
    for command, action in writes:
        with raises_code(StateError, "operator_readonly"):
            operators.check_cli_access(store, "VIC", command, action, environ=STRICT)


def test_check_cli_access_customer_and_rental_reads_all_visible(store: Store) -> None:
    # Every read action named for customer and rental must stay visible
    # to a viewer; none may be silently dropped from the table.
    seed_people(store)
    reads = [
        ("customer", "list"),
        ("customer", "show"),
        ("customer", "balance"),
        ("customer", "trade-show"),
        ("customer", "trade-list"),
        ("customer", "pickup-check"),
        ("rental", "show"),
        ("rental", "list"),
        ("rental", "handover"),
        ("rental", "extend-quote"),
        ("rental", "scan"),
        ("rental", "partial-returns"),
        ("rental", "fuel-list"),
    ]
    for command, action in reads:
        row = operators.check_cli_access(store, "VIC", command, action, environ=STRICT)
        assert row is not None and row["code"] == "VIC", (command, action)
    # pickup-list exposes the identity document reference, so it stays
    # a write for viewers even though pickup-check is a read.
    with raises_code(StateError, "operator_readonly"):
        operators.check_cli_access(store, "VIC", "customer", "pickup-list", environ=STRICT)


def test_check_cli_access_unclassified_commands_fail_closed(store: Store) -> None:
    seed_people(store)
    # A command or action nobody classified yet counts as a write.
    with raises_code(StateError, "operator_readonly"):
        operators.check_cli_access(store, "VIC", "teleport", "now", environ=STRICT)
    with raises_code(StateError, "operator_readonly"):
        operators.check_cli_access(store, "VIC", "report", "future-report", environ=STRICT)
    row = operators.check_cli_access(store, "OLI", "teleport", "now", environ=STRICT)
    assert row is not None and row["code"] == "OLI"


def test_check_cli_access_admin_only_commands(store: Store) -> None:
    seed_people(store)
    for command, action in [("operator", "create"), ("operator", "deactivate"), ("restore", None)]:
        with raises_code(StateError, "operator_forbidden"):
            operators.check_cli_access(store, "OLI", command, action, environ=STRICT)
        row = operators.check_cli_access(store, "ADA", command, action, environ=STRICT)
        assert row is not None and row["code"] == "ADA", (command, action)


def test_check_cli_access_bootstrap_until_first_admin(store: Store) -> None:
    # init always runs, and the first operator can be created by anyone
    # while no active admin exists -- otherwise strict mode could never
    # be switched on for an existing database.
    assert operators.check_cli_access(store, "local", "init", environ=STRICT) is None
    assert operators.check_cli_access(store, "local", "operator", "create", environ=STRICT) is None
    operators.create_operator(store, "local", "VIC", "Vic Viewer", role="viewer")
    assert operators.check_cli_access(store, "local", "operator", "create", environ=STRICT) is None
    operators.create_operator(store, "local", "ADA", "Ada Admin", role="admin")
    with raises_code(NotFoundError, "operator_unknown"):
        operators.check_cli_access(store, "local", "operator", "create", environ=STRICT)


def test_check_cli_access_inactive_operator_refused(store: Store) -> None:
    seed_people(store)
    operators.deactivate_operator(store, "ADA", "OLI")
    with raises_code(StateError, "operator_inactive"):
        operators.check_cli_access(store, "OLI", "depot", "list", environ=STRICT)


def test_check_restore_access_requires_admin_in_the_backup(store: Store, tmp_path: Path) -> None:
    seed_people(store)
    backup = tmp_path / "backup.db"
    store.connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    backup.write_bytes(Path(store.path).read_bytes())
    assert operators.check_restore_access(backup, "NOBODY", environ=OFF) is None
    row = operators.check_restore_access(backup, "ADA", environ=STRICT)
    assert row is not None and row["role"] == "admin"
    with raises_code(StateError, "operator_forbidden"):
        operators.check_restore_access(backup, "OLI", environ=STRICT)
    with raises_code(NotFoundError, "operator_unknown"):
        operators.check_restore_access(backup, "NOBODY", environ=STRICT)


def test_check_restore_access_old_backup_has_nobody_registered(tmp_path: Path) -> None:
    old = tmp_path / "old.db"
    connection = sqlite3.connect(old)
    connection.execute("CREATE TABLE depots (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    with raises_code(NotFoundError, "operator_unknown"):
        operators.check_restore_access(old, "ADA", environ=STRICT)


def test_check_restore_access_corrupt_backup_is_bad_backup(tmp_path: Path) -> None:
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not a sqlite database at all" * 20)
    with raises_code(KitwardError, "bad_backup", exit_status=2):
        operators.check_restore_access(corrupt, "ADA", environ=STRICT)


# -- end to end through the CLI ----------------------------------------------


def run_cli(db: Path, actor: str, *args: str) -> int:
    return main(["--db", str(db), "--actor", actor, *args])


def test_cli_without_strict_mode_keeps_current_behaviour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("KITWARD_REQUIRE_OPERATOR", raising=False)
    db = tmp_path / "kitward.db"
    assert run_cli(db, "anyone", "init") == 0
    assert run_cli(db, "anyone", "depot", "add", "--code", "MAIN", "--name", "Main depot") == 0


def test_cli_strict_mode_bootstrap_and_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capsys
) -> None:
    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "1")
    db = tmp_path / "kitward.db"
    assert run_cli(db, "local", "init") == 0
    # Unknown actors cannot write, and the refusal writes nothing.
    assert run_cli(db, "NOBODY", "depot", "add", "--code", "MAIN", "--name", "Main") == 1
    assert "error [operator_unknown]" in capsys.readouterr().err
    # Bootstrap: the first admin can be created before anyone is known.
    assert (
        run_cli(
            db, "local", "operator", "create", "--code", "ADA", "--name", "Ada", "--role", "admin"
        )
        == 0
    )
    assert run_cli(db, "ADA", "depot", "add", "--code", "MAIN", "--name", "Main depot") == 0
    # Once an admin exists, unknown actors cannot create operators.
    assert (
        run_cli(
            db, "NOBODY", "operator", "create", "--code", "EVE", "--name", "Eve", "--role", "admin"
        )
        == 1
    )
    assert "error [operator_unknown]" in capsys.readouterr().err


def test_cli_strict_mode_viewer_and_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capsys
) -> None:
    monkeypatch.setenv("KITWARD_REQUIRE_OPERATOR", "1")
    db = tmp_path / "kitward.db"
    assert run_cli(db, "local", "init") == 0
    assert (
        run_cli(
            db, "local", "operator", "create", "--code", "ADA", "--name", "Ada", "--role", "admin"
        )
        == 0
    )
    assert (
        run_cli(
            db, "ADA", "operator", "create", "--code", "VIC", "--name", "Vic", "--role", "viewer"
        )
        == 0
    )
    assert run_cli(db, "ADA", "depot", "add", "--code", "MAIN", "--name", "Main depot") == 0
    assert run_cli(db, "VIC", "depot", "list") == 0
    capsys.readouterr()
    assert run_cli(db, "VIC", "depot", "add", "--code", "EAST", "--name", "East depot") == 1
    assert "error [operator_readonly]" in capsys.readouterr().err
    assert run_cli(db, "ADA", "operator", "deactivate", "VIC") == 0
    assert run_cli(db, "VIC", "depot", "list") == 1
    assert "error [operator_inactive]" in capsys.readouterr().err


def test_cli_operator_commands_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: Capsys
) -> None:
    monkeypatch.delenv("KITWARD_REQUIRE_OPERATOR", raising=False)
    db = tmp_path / "kitward.db"
    assert run_cli(db, "local", "init") == 0
    assert (
        run_cli(
            db, "local", "operator", "create", "--code", "ADA", "--name", "Ada", "--role", "admin"
        )
        == 0
    )
    assert run_cli(db, "local", "operator", "show", "ADA") == 0
    assert "ADA" in capsys.readouterr().out
    assert run_cli(db, "local", "operator", "list") == 0
    assert "ADA" in capsys.readouterr().out
    assert run_cli(db, "local", "operator", "deactivate", "ADA") == 1
    assert "error [last_admin]" in capsys.readouterr().err


def test_create_operator_absurd_role_is_typed_and_writes_nothing(store: Store) -> None:
    # A role with an absurd digit count must be refused typed, never
    # rendered into the error message (int-to-text limit crash).
    with raises_code(ValidationError, "bad_choice"):
        operators.create_operator(store, "setup", "ADA", "Ada", role=10**5000)  # type: ignore[arg-type]
    assert operators.list_operators(store, include_inactive=True) == []


def test_strict_mode_non_string_value_is_refused() -> None:
    for value in (None, 1, b"1"):
        with raises_code(ValidationError, "bad_require_operator", exit_status=2):
            operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value})  # type: ignore[dict-item]


def test_strict_mode_garbage_value_is_not_echoed_wholesale() -> None:
    with raises_code(ValidationError, "bad_require_operator") as caught:
        operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": "x" * 100_000})
    assert len(str(caught.value)) < 200


def test_check_cli_access_unhashable_command_or_action_is_typed(store: Store) -> None:
    seed_people(store)
    with raises_code(ValidationError, "bad_command"):
        operators.check_cli_access(store, "ADA", ["depot"], "list", environ=STRICT)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_command"):
        operators.check_cli_access(store, "ADA", "operator", ["create"], environ=STRICT)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_command"):
        operators.check_cli_access(store, "ADA", "depot", ["list"], environ=STRICT)  # type: ignore[arg-type]


def test_check_restore_access_absurd_source_is_typed() -> None:
    for source in (10**5000, None):
        with raises_code(KitwardError, "db_open", exit_status=2):
            operators.check_restore_access(source, "ADA", environ=STRICT)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("filename", "create", "inserts"),
    [
        (
            "float-active.db",
            "CREATE TABLE operators (code TEXT, role TEXT, active REAL)",
            ("INSERT INTO operators VALUES ('ADA', 'admin', 1.0)",),
        ),
        # An operators table without the role/active columns is a corrupt
        # backup, not a crash: strict restore must refuse it typed.
        (
            "malformed.db",
            "CREATE TABLE operators (id INTEGER PRIMARY KEY, code TEXT)",
            ("INSERT INTO operators(code) VALUES ('ADA')",),
        ),
        # No uniqueness can hold two rows for one code; which one governs
        # is ambiguous, so the backup is refused rather than trusting
        # whichever row comes first.
        (
            "ambiguous.db",
            "CREATE TABLE operators (code TEXT, role TEXT, active INTEGER)",
            (
                "INSERT INTO operators VALUES ('ADA', 'admin', 1)",
                "INSERT INTO operators VALUES ('ADA', 'viewer', 0)",
            ),
        ),
    ],
    ids=["non-integer-active", "malformed-operators-table", "duplicate-operator-rows"],
)
def test_check_restore_access_malformed_operators_is_bad_backup(
    tmp_path: Path, filename: str, create: str, inserts: tuple[str, ...]
) -> None:
    malformed = tmp_path / filename
    connection = sqlite3.connect(malformed)
    connection.execute(create)
    for insert in inserts:
        connection.execute(insert)
    connection.commit()
    connection.close()
    with raises_code(KitwardError, "bad_backup", exit_status=2):
        operators.check_restore_access(malformed, "ADA", environ=STRICT)
