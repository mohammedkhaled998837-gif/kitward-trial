"""Property laws for operators, against a first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from conftest import audit_count, raises_code
from kitward import operators
from kitward.errors import (
    ConflictError,
    EnvironmentError_,
    NotFoundError,
    StateError,
    ValidationError,
)
from kitward.store import Store

STRICT = {"KITWARD_REQUIRE_OPERATOR": "1"}
OFF = {"KITWARD_REQUIRE_OPERATOR": "0"}
ROLES = ("admin", "operator", "viewer")


def snapshot(store: Store) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    return (
        store.fetch_all("SELECT * FROM operators ORDER BY id"),
        store.fetch_all("SELECT * FROM audit_log ORDER BY id"),
    )


def seed_roles(store: Store) -> dict[str, dict[str, Any]]:
    rows = {}
    for code, role in (("ADA", "admin"), ("OLI", "operator"), ("VIC", "viewer")):
        rows[code] = operators.create_operator(store, "setup", code, code.title(), role=role)
    return rows


def test_seeded_registry_walk_agrees_with_model(store: Store) -> None:
    rng = random.Random(20261226)
    pool = [f"OP-{index}" for index in range(8)] + ["ADA", "BEA"]
    model: dict[str, dict[str, Any]] = {}  # code -> {role, active}
    audits = 0
    counts = {
        "create": 0,
        "duplicate": 0,
        "deactivate": 0,
        "noop": 0,
        "last_admin": 0,
        "unknown": 0,
    }

    def active_admins() -> int:
        return sum(1 for row in model.values() if row["role"] == "admin" and row["active"])

    # The first registration is an admin, so the guard has something to keep.
    operators.create_operator(store, "setup", "ADA", "Ada", role="admin")
    model["ADA"] = {"role": "admin", "active": 1}
    audits += 1
    for step in range(300):
        code = rng.choice(pool)
        before = snapshot(store)
        if rng.random() < 0.5:
            role = rng.choice(ROLES)
            if code in model:
                with raises_code(ConflictError, "duplicate_code"):
                    operators.create_operator(store, "ADA", code, "Name", role=role)
                assert snapshot(store) == before
                counts["duplicate"] += 1
            else:
                row = operators.create_operator(store, "ADA", code, f" {code} ", role=role)
                assert row["name"] == code and row["role"] == role and row["active"] == 1
                model[code] = {"role": role, "active": 1}
                audits += 1
                counts["create"] += 1
        else:
            known = model.get(code)
            if known is None:
                with raises_code(NotFoundError, "operator_not_found"):
                    operators.deactivate_operator(store, "ADA", code)
                assert snapshot(store) == before
                counts["unknown"] += 1
            elif not known["active"]:
                row = operators.deactivate_operator(store, "ADA", code)
                assert row["active"] == 0 and snapshot(store) == before  # no-op, no audit
                counts["noop"] += 1
            elif known["role"] == "admin" and active_admins() == 1:
                with raises_code(ConflictError, "last_admin"):
                    operators.deactivate_operator(store, "ADA", code)
                assert snapshot(store) == before
                counts["last_admin"] += 1
            else:
                row = operators.deactivate_operator(store, "ADA", code)
                assert row["active"] == 0
                known["active"] = 0
                audits += 1
                counts["deactivate"] += 1
        # After every step the registry, listings, and audit agree exactly,
        # and strict mode can never be left without an active admin.
        assert active_admins() >= 1
        everyone = operators.list_operators(store, include_inactive=True)
        assert [row["code"] for row in everyone] == sorted(model)
        for row in everyone:
            assert (row["role"], row["active"]) == (
                model[row["code"]]["role"],
                model[row["code"]]["active"],
            )
        active = operators.list_operators(store)
        assert [row["code"] for row in active] == sorted(
            code for code, row in model.items() if row["active"]
        )
        assert audit_count(store) == audits
        if step % 50 == 0:
            for known_code in model:
                assert operators.get_operator(store, f" {known_code} ")["code"] == known_code
    assert all(count > 0 for count in counts.values()), counts
    # Audit rows attribute every effective change, in order, exactly once.
    trail = store.fetch_all("SELECT actor, action, entity, detail FROM audit_log ORDER BY id")
    assert all(row["entity"] == "operator" for row in trail)
    assert trail[0]["actor"] == "setup" and trail[0]["detail"] == "ADA (admin)"
    assert sum(1 for row in trail if row["action"] == "operator.create") == counts["create"] + 1
    assert sum(1 for row in trail if row["action"] == "operator.deactivate") == counts["deactivate"]


def test_require_operator_precedence_matrix(store: Store) -> None:
    seed_roles(store)
    operators.create_operator(store, "ADA", "BEA", "Bea", role="admin")
    operators.deactivate_operator(store, "ADA", "BEA")
    operators.deactivate_operator(store, "ADA", "VIC")
    # (actor, write, admin) -> admitted role, or the exact refusal code.
    # Precedence: unknown, then inactive, then forbidden, then readonly --
    # so an inactive viewer asking for admin hears "inactive", and an
    # active viewer asking for admin hears "forbidden", never "readonly".
    cases: list[tuple[str, bool, bool, str]] = []
    for write in (False, True):
        for admin in (False, True):
            cases += [
                ("ADA", write, admin, "admin"),
                ("OLI", write, admin, "operator" if not admin else "operator_forbidden"),
                ("VIC", write, admin, "operator_inactive"),
                ("BEA", write, admin, "operator_inactive"),
                ("NOBODY", write, admin, "operator_unknown"),
                ("ada", write, admin, "operator_unknown"),  # exact, case-sensitive
            ]
    operators.create_operator(store, "ADA", "WYN", "Wyn", role="viewer")
    cases += [
        ("WYN", False, False, "viewer"),
        ("WYN", True, False, "operator_readonly"),
        ("WYN", False, True, "operator_forbidden"),
        ("WYN", True, True, "operator_forbidden"),
    ]
    before = snapshot(store)
    for actor, write, admin, expected in cases:
        if expected in ROLES:
            row = operators.require_operator(store, actor, write=write, admin=admin)
            assert row["code"] == actor and row["role"] == expected, (actor, write, admin)
        else:
            error = NotFoundError if expected == "operator_unknown" else StateError
            with raises_code(error, expected):
                operators.require_operator(store, actor, write=write, admin=admin)
    # The actor is stripped before matching; reads write nothing.
    assert operators.require_operator(store, "  ADA\t")["code"] == "ADA"
    assert snapshot(store) == before
    for blank in ("", "   ", None, 7, ["ADA"]):
        with raises_code(ValidationError, "blank"):
            operators.require_operator(store, blank)  # type: ignore[arg-type]


def test_cli_classification_law(store: Store, tmp_path: Path) -> None:
    seed_roles(store)
    reads = [
        (command, action)
        for command, actions in operators._READ_ACTIONS.items()
        for action in sorted(actions)
    ]
    assert len(reads) > 100  # the table really is the whole surface
    for command, action in reads:
        for actor in ("ADA", "OLI", "VIC"):
            row = operators.check_cli_access(store, actor, command, action, environ=STRICT)
            assert row is not None and row["code"] == actor, (command, action, actor)
        # A near-miss action nobody classified fails closed as a write.
        with raises_code(StateError, "operator_readonly"):
            operators.check_cli_access(store, "VIC", command, f"{action}-x", environ=STRICT)
    for command in operators._READ_COMMANDS:
        for action in (None, "anything"):
            row = operators.check_cli_access(store, "VIC", command, action, environ=STRICT)
            assert row is not None and row["code"] == "VIC", (command, action)
    admin_only = [("restore", None), ("operator", "create"), ("operator", "deactivate")]
    for command, action in admin_only:
        for actor in ("OLI", "VIC"):
            with raises_code(StateError, "operator_forbidden"):
                operators.check_cli_access(store, actor, command, action, environ=STRICT)
        row = operators.check_cli_access(store, "ADA", command, action, environ=STRICT)
        assert row is not None and row["code"] == "ADA"
    # Unclassified commands are writes: operator yes, viewer no, nobody never.
    for command, action in (
        ("teleport", "now"),
        ("export", None),
        ("backup", None),
        ("import", None),
    ):
        assert operators.check_cli_access(store, "OLI", command, action, environ=STRICT) is not None
        with raises_code(StateError, "operator_readonly"):
            operators.check_cli_access(store, "VIC", command, action, environ=STRICT)
        with raises_code(NotFoundError, "operator_unknown"):
            operators.check_cli_access(store, "NOBODY", command, action, environ=STRICT)
    # Strict mode off enforces nothing, not even argument shape; a garbage
    # switch value is refused before even the always-open init command.
    assert operators.check_cli_access(store, None, ["depot"], environ=OFF) is None  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_require_operator"):
        operators.check_cli_access(
            store, "ADA", "init", environ={"KITWARD_REQUIRE_OPERATOR": "maybe"}
        )
    assert operators.check_cli_access(store, " ", "init", environ=STRICT) is None
    for command, action in ((["depot"], "list"), ("depot", ["list"]), (None, None), (7, "list")):
        with raises_code(ValidationError, "bad_command"):
            operators.check_cli_access(store, "ADA", command, action, environ=STRICT)  # type: ignore[arg-type]
    # Bootstrap: operator create is open exactly while no active admin
    # exists -- viewers and inactive admins do not close the window.
    fresh = Store.open(tmp_path / "fresh.db")
    try:
        assert (
            operators.check_cli_access(fresh, "local", "operator", "create", environ=STRICT) is None
        )
        operators.create_operator(fresh, "local", "VIC", "Vic", role="viewer")
        assert (
            operators.check_cli_access(fresh, "local", "operator", "create", environ=STRICT) is None
        )
        fresh.connection.execute(
            "INSERT INTO operators(code, name, role, active, created_at) "
            "VALUES ('OLD', 'Old', 'admin', 0, '2026-01-01T00:00:00Z')"
        )
        assert (
            operators.check_cli_access(fresh, "local", "operator", "create", environ=STRICT) is None
        )
        operators.create_operator(fresh, "local", "ADA", "Ada", role="admin")
        with raises_code(NotFoundError, "operator_unknown"):
            operators.check_cli_access(fresh, "local", "operator", "create", environ=STRICT)
        # Deactivate is never part of the bootstrap opening.
        with raises_code(StateError, "operator_forbidden"):
            operators.check_cli_access(fresh, "VIC", "operator", "deactivate", environ=STRICT)
    finally:
        fresh.close()


def test_strict_env_parsing_law() -> None:
    truthy, falsy = ("1", "true", "yes", "on"), ("", "0", "false", "no", "off")
    for word in truthy + falsy:
        for variant in {
            word,
            word.upper(),
            word.title(),
            word.swapcase(),
            f" {word} ",
            f"\t{word}\n",
        }:
            expected = word in truthy
            assert operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": variant}) is expected
    assert operators.strict_mode_enabled({}) is False
    assert operators.strict_mode_enabled({"OTHER": "1"}) is False
    rng = random.Random(7)
    alphabet = "01truefalsynoh "
    for _ in range(200):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randrange(0, 8)))
        cleaned = value.strip().lower()
        if cleaned in truthy:
            assert operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value}) is True
        elif cleaned in falsy:
            assert operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value}) is False
        else:
            with raises_code(ValidationError, "bad_require_operator"):
                operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": value})
    for near_miss in ("2", "-1", "1.0", "t", "y", "enable", "enabled", "o n", "yes please"):
        with raises_code(ValidationError, "bad_require_operator"):
            operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": near_miss})
    for garbage in (None, 1, 0, True, b"1", ["1"]):
        with raises_code(ValidationError, "bad_require_operator"):
            operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": garbage})  # type: ignore[dict-item]
    # The refused value is never echoed, however long it is.
    with pytest.raises(ValidationError) as caught:
        operators.strict_mode_enabled({"KITWARD_REQUIRE_OPERATOR": "secret-" + "x" * 100_000})
    assert "secret" not in str(caught.value) and len(str(caught.value)) < 200


def test_create_validation_precedence_and_boundaries(store: Store) -> None:
    seed_roles(store)
    # Stacked faults pin the order: actor, code, name, role, duplicate.
    stacked: list[tuple[tuple[Any, Any, Any], dict[str, Any], str]] = [
        ((" ", "bad code!", " "), {"role": "nope"}, "blank"),  # actor first
        (("ADA", "bad code!", " "), {"role": "nope"}, "bad_code"),  # then code
        (("ADA", "NEW", " "), {"role": "nope"}, "blank"),  # then name
        (("ADA", "ADA", "Duplicate"), {"role": "nope"}, "bad_choice"),  # role before duplicate
        (("ADA", "ADA", "Duplicate"), {"role": "admin"}, "duplicate_code"),
    ]
    for args, kwargs, code in stacked:
        before = snapshot(store)
        with raises_code(ValidationError if code != "duplicate_code" else ConflictError, code):
            operators.create_operator(store, *args, **kwargs)
        assert snapshot(store) == before
    # A deactivated code stays taken forever; codes are never recycled.
    operators.deactivate_operator(store, "ADA", "VIC")
    with raises_code(ConflictError, "duplicate_code"):
        operators.create_operator(store, "ADA", "VIC", "Vic Again", role="viewer")
    # Code shape: 64 characters admitted, 65 refused for length before
    # shape; leading punctuation refused, inner dot/dash/underscore fine.
    longest = operators.create_operator(store, "ADA", "A" * 64, "Long")
    assert longest["code"] == "A" * 64
    with raises_code(ValidationError, "too_long"):
        operators.create_operator(store, "ADA", "A" * 65, "Long")
    for bad in (".ADA", "-ADA", "_ADA", "A DA", "A/DA", "ÅDA", "A" * 63 + "!"):
        with raises_code(ValidationError, "bad_code"):
            operators.create_operator(store, "ADA", bad, "Name")
    dotted = operators.create_operator(store, "ADA", "a.b-c_d9", "Dotted")
    assert dotted["code"] == "a.b-c_d9"
    # Name and actor length boundaries, stripped before measuring.
    assert operators.create_operator(store, "ADA", "MAX", "n" * 200)["name"] == "n" * 200
    with raises_code(ValidationError, "too_long"):
        operators.create_operator(store, "ADA", "OVER", "n" * 201)
    padded = operators.create_operator(store, " " + "a" * 120 + " ", "PAD", "Pad")
    assert padded["code"] == "PAD"
    trail = store.fetch_all("SELECT actor FROM audit_log WHERE detail LIKE 'PAD%'")
    assert trail[0]["actor"] == "a" * 120
    with raises_code(ValidationError, "too_long"):
        operators.create_operator(store, "a" * 121, "OVER2", "Name")
    # Non-text fields refuse as blank; role is exact and never rendered.
    for args in (
        (None, "NEW", "Name"),
        ("ADA", None, "Name"),
        ("ADA", "NEW", 7),
        ("ADA", ["NEW"], "Name"),
    ):
        with raises_code(ValidationError, "blank"):
            operators.create_operator(store, *args)  # type: ignore[arg-type]
    for role in ("Admin", "ADMIN", " admin", "", None, ["admin"], 10**5000):
        with pytest.raises(ValidationError) as caught:
            operators.create_operator(store, "ADA", "NEW", "Name", role=role)  # type: ignore[arg-type]
        assert caught.value.code == "bad_choice" and len(str(caught.value)) < 200
    # get/deactivate validate shape before existence, strip, and the
    # deactivating actor need not be registered at the domain level.
    with raises_code(ValidationError, "bad_code"):
        operators.get_operator(store, "bad code!")
    with raises_code(ValidationError, "blank"):
        operators.deactivate_operator(store, " ", "NOBODY")
    assert operators.deactivate_operator(store, "anyone", " OLI ")["active"] == 0


def backup_file(path: Path, rows: list[tuple[Any, Any, Any]] | None) -> Path:
    connection = sqlite3.connect(path)
    if rows is not None:
        connection.execute("CREATE TABLE operators (code TEXT, role TEXT, active)")
        connection.executemany("INSERT INTO operators VALUES (?, ?, ?)", rows)
    else:
        connection.execute("CREATE TABLE depots (id INTEGER PRIMARY KEY)")
    connection.commit()
    connection.close()
    return path


def test_restore_access_law(tmp_path: Path) -> None:
    # Role x active matrix for the restoring actor, exact refusal codes.
    matrix = [
        (("ADA", "admin", 1), None),
        (("ADA", "operator", 1), "operator_forbidden"),
        (("ADA", "viewer", 1), "operator_forbidden"),
        (("ADA", "admin", 0), "operator_inactive"),
        (("ADA", "viewer", 0), "operator_inactive"),
        (("BOB", "admin", 1), "operator_unknown"),
    ]
    for index, (row, refusal) in enumerate(matrix):
        path = backup_file(tmp_path / f"case{index}.db", [row])
        original = path.read_bytes()
        if refusal is None:
            admitted = operators.check_restore_access(path, " ADA ", environ=STRICT)
            assert admitted == {"code": "ADA", "role": "admin", "active": 1}
        else:
            error = NotFoundError if refusal == "operator_unknown" else StateError
            with raises_code(error, refusal):
                operators.check_restore_access(path, "ADA", environ=STRICT)
        assert path.read_bytes() == original  # checking never modifies the backup
    # Malformed registries are bad backups, never guesses: bad role,
    # non-integer or out-of-range active, duplicate rows for the actor.
    malformed: list[list[tuple[Any, Any, Any]]] = [
        [("ADA", "superuser", 1)],
        [("ADA", None, 1)],
        [("ADA", "admin", 2)],
        [("ADA", "admin", -1)],
        [("ADA", "admin", 1.0)],
        [("ADA", "admin", "1")],
        [("ADA", "admin", None)],
        [("ADA", "admin", 1), ("ADA", "admin", 1)],
    ]
    for index, rows in enumerate(malformed):
        path = backup_file(tmp_path / f"bad{index}.db", rows)
        with raises_code(EnvironmentError_, "bad_backup"):
            operators.check_restore_access(path, "ADA", environ=STRICT)
    # Duplicates of some other code do not block the restoring admin.
    path = backup_file(
        tmp_path / "dup-other.db",
        [("ADA", "admin", 1), ("BOB", "viewer", 1), ("BOB", "viewer", 0)],
    )
    assert operators.check_restore_access(path, "ADA", environ=STRICT) is not None
    # No operators table (or an empty file) means nobody is registered.
    for name, rows in (("old.db", None),):
        with raises_code(NotFoundError, "operator_unknown"):
            operators.check_restore_access(
                backup_file(tmp_path / name, rows), "ADA", environ=STRICT
            )
    empty = tmp_path / "empty.db"
    empty.write_bytes(b"")
    with raises_code(NotFoundError, "operator_unknown"):
        operators.check_restore_access(empty, "ADA", environ=STRICT)
    # Unopenable sources are environment errors; actor shape is judged
    # before the source, and strict mode off judges nothing at all.
    for source in (tmp_path / "missing.db", tmp_path):
        with raises_code(EnvironmentError_, "db_open"):
            operators.check_restore_access(source, "ADA", environ=STRICT)
    with raises_code(ValidationError, "blank"):
        operators.check_restore_access(10**5000, " ", environ=STRICT)  # type: ignore[arg-type]
    assert operators.check_restore_access(10**5000, " ", environ=OFF) is None  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_require_operator"):
        operators.check_restore_access(empty, "ADA", environ={"KITWARD_REQUIRE_OPERATOR": "maybe"})
