"""Property stocktake laws: seeded fleets against a first-principles model."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import random
from collections import UserList
from pathlib import Path
from typing import Any

import pytest

from conftest import insert_asset, insert_category, insert_depot, run_cli_json, write_json_file
from kitward import stocktake
from kitward.errors import KitwardError
from kitward.store import Store

STATUSES = ("available", "maintenance", "retired", "lost")
EXPECTED = ("available", "maintenance")
NAMES = (
    "Generator 9kW",
    "=SUM(A1:A9)",
    "Crane, tower",
    'Quote "inside"',
    "Line\nbreak",
    "Ünïcodé — π",
    "  padded  ",
    "O'Brien",
)
DEPOTS = (
    ("NORTH", "North depot", 1),
    ("SOUTH", "South, depot", 1),
    ("EAST", "East (closed)", 0),
    ("WEST", "West depot", 1),
    ("CENTRAL", "Central\ndepot", 1),
    ("EMPTY", "Empty depot", 1),
)


def _snapshot(store: Store) -> dict[str, list[dict[str, Any]]]:
    tables = ("depots", "categories", "assets", "audit_log")
    return {t: store.fetch_all(f"SELECT * FROM {t} ORDER BY id") for t in tables}  # noqa: S608


def _entry(asset: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
    entry = {key: asset[key] for key in ("code", "name", "status", "depot_code")}
    if reason is not None:
        entry["reason"] = reason
    return entry


def _model(
    depot: dict[str, Any], assets: list[dict[str, Any]], seen_codes: list[str]
) -> dict[str, Any]:
    """The documented comparison, rebuilt from the register alone."""
    by_code = {asset["code"]: asset for asset in assets}
    shelf = [a for a in assets if a["depot_code"] == depot["code"] and a["status"] in EXPECTED]
    expected = sorted(shelf, key=lambda asset: asset["code"])
    seen = sorted((by_code[code] for code in seen_codes), key=lambda asset: asset["code"])
    expected_codes = {asset["code"] for asset in expected}
    seen_set = set(seen_codes)
    matched = [asset for asset in expected if asset["code"] in seen_set]
    missing = [asset for asset in expected if asset["code"] not in seen_set]
    unexpected = [asset for asset in seen if asset["code"] not in expected_codes]

    def reason(asset: dict[str, Any]) -> str:
        return asset["status"] if asset["status"] in ("retired", "lost") else "other_depot"

    def by_status(rows: list[dict[str, Any]], statuses: tuple[str, ...]) -> dict[str, int]:
        return {status: sum(1 for row in rows if row["status"] == status) for status in statuses}

    return {
        "depot_code": depot["code"],
        "depot_name": depot["name"],
        "depot_active": bool(depot["active"]),
        "expected": [_entry(a) for a in expected],
        "seen": [_entry(a) for a in seen],
        "matched": [_entry(a) for a in matched],
        "missing": [_entry(a) for a in missing],
        "unexpected": [_entry(a, reason(a)) for a in unexpected],
        **{
            f"{k}_count": len(v)
            for k, v in [
                ("expected", expected),
                ("seen", seen),
                ("matched", matched),
                ("missing", missing),
                ("unexpected", unexpected),
            ]
        },
        "expected_by_status": by_status(expected, EXPECTED),
        "seen_by_status": by_status(seen, STATUSES),
        "missing_by_status": by_status(missing, EXPECTED),
        "clean": not missing and not unexpected,
    }


def _seed(
    store: Store, seed: int = 20261226
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    rng = random.Random(seed)
    category_id = insert_category(store, "TOOL")
    depots: dict[str, dict[str, Any]] = {}
    for code, name, active in DEPOTS:
        depot_id = insert_depot(store, code, name=name, active=active)
        depots[code] = {"id": depot_id, "code": code, "name": name, "active": active}
    prefixes = ["GEN", "drill", "SAW_1", "PUMP.2", "A9"]
    assets: list[dict[str, Any]] = []
    for index in range(90):
        depot_code = rng.choice([code for code, _, _ in DEPOTS if code != "EMPTY"])
        status = rng.choices(STATUSES, weights=[55, 15, 15, 15])[0]
        asset = {
            "code": f"{prefixes[index % len(prefixes)]}-{index:03d}",
            "name": rng.choice(NAMES),
            "status": status,
            "depot_code": depot_code,
        }
        insert_asset(
            store,
            asset["code"],
            depots[depot_code]["id"],
            category_id,
            name=asset["name"],
            status=status,
        )
        assets.append(asset)
    return depots, assets


def _detail(result: dict[str, Any]) -> str:
    def codes(key: str) -> str:
        return ", ".join(entry["code"] for entry in result[key]) or "none"

    return (
        f"expected {result['expected_count']}, seen {result['seen_count']}, "
        f"matched {result['matched_count']} ({codes('matched')}), "
        f"missing {result['missing_count']} ({codes('missing')}), "
        f"unexpected {result['unexpected_count']} ({codes('unexpected')})"
    )


def test_seeded_single_depot_counts_match_the_model(store: Store) -> None:
    depots, assets = _seed(store)
    rng = random.Random(7)
    all_codes = [asset["code"] for asset in assets]
    reasons: set[str] = set()
    clean_seen: set[bool] = set()
    before = _snapshot(store)

    for position, (code, depot) in enumerate(depots.items()):
        if position == 0:  # a clean count: exactly the expected shelf
            seen = [
                a["code"] for a in assets if a["depot_code"] == code and a["status"] in EXPECTED
            ]
        elif position == 1:  # an empty count: everything expected is missing
            seen = []
        else:
            seen = rng.sample(all_codes, rng.randrange(0, 35))
        shuffled = seen[:]
        rng.shuffle(shuffled)
        padded = [f"  {item} " if index % 3 == 0 else item for index, item in enumerate(shuffled)]

        result = stocktake.stocktake(store, f" {code} ", padded)
        assert result == _model(depot, assets, seen)
        assert stocktake.stocktake(store, code, list(reversed(seen))) == result
        reasons.update(entry["reason"] for entry in result["unexpected"])
        clean_seen.add(result["clean"])
        # Partition identities, independent of the model above.
        codes = {
            k: {e["code"] for e in result[k]}
            for k in ("matched", "missing", "expected", "unexpected", "seen")
        }
        assert codes["matched"] | codes["missing"] == codes["expected"]
        assert codes["matched"] | codes["unexpected"] == codes["seen"]
        assert result["matched_count"] + result["missing_count"] == result["expected_count"]
        assert result["matched_count"] + result["unexpected_count"] == result["seen_count"]
        assert sum(result["seen_by_status"].values()) == result["seen_count"]
        assert "recorded" not in result

    assert reasons == {"other_depot", "retired", "lost"}
    assert clean_seen == {True, False}
    assert _snapshot(store) == before  # a count is a pure read


def test_seeded_fleet_counts_match_the_model(store: Store) -> None:
    depots, assets = _seed(store)
    rng = random.Random(11)
    shuffled = [asset["code"] for asset in assets]
    rng.shuffle(shuffled)
    # Disjoint seen sets: one physical asset cannot be in two places.
    chunks = {
        "CENTRAL": shuffled[:14],
        "EAST": shuffled[14:22],
        "NORTH": shuffled[22:40],
        "SOUTH": shuffled[40:47],
    }
    before = _snapshot(store)

    result = stocktake.fleet_stocktake(store, dict(reversed(list(chunks.items()))))
    expected_depots = [_model(depots[code], assets, chunks[code]) for code in sorted(chunks)]
    assert result["depots"] == expected_depots
    assert result["uncounted_depots"] == ["EMPTY", "WEST"]
    assert result["complete"] is False
    assert result["clean"] is all(depot["clean"] for depot in expected_depots)
    count_keys = ("expected", "seen", "matched", "missing", "unexpected")
    assert result["totals"] == {
        "depots_counted": len(expected_depots),
        **{f"{k}_count": sum(d[f"{k}_count"] for d in expected_depots) for k in count_keys},
        "clean_depots": sum(1 for d in expected_depots if d["clean"]),
        "discrepancy_depots": sum(1 for d in expected_depots if not d["clean"]),
    }
    # Seen order and mapping order never change the answer.
    reordered = {code: list(reversed(seen)) for code, seen in reversed(list(chunks.items()))}
    assert stocktake.fleet_stocktake(store, reordered) == result

    full = {code: [] for code in depots}
    full.update(chunks)
    complete = stocktake.fleet_stocktake(store, full)
    assert complete["complete"] is True
    assert complete["uncounted_depots"] == []
    assert [d["depot_code"] for d in complete["depots"]] == sorted(depots)

    empty = stocktake.fleet_stocktake(store, {})
    assert empty["depots"] == []
    assert empty["uncounted_depots"] == sorted(depots)
    assert empty["complete"] is False
    assert empty["clean"] is True  # no counted depot has a discrepancy
    assert set(empty["totals"].values()) == {0}
    assert _snapshot(store) == before


def test_record_law_audit_rows_and_refusals(store: Store) -> None:
    depots, assets = _seed(store)
    north_seen = [
        a["code"] for a in assets if a["depot_code"] == "NORTH" and a["status"] in EXPECTED
    ]
    clean = stocktake.record_stocktake(store, "  counter one ", "NORTH", north_seen)
    assert clean == {**_model(depots["NORTH"], assets, north_seen), "recorded": True}
    assert clean["clean"] is True

    south_code = next(a["code"] for a in assets if a["depot_code"] == "SOUTH")
    discrepancy_seen = [*north_seen[1:], south_code]
    discrepancy = stocktake.record_stocktake(store, "counter two", "NORTH", discrepancy_seen)
    assert discrepancy["clean"] is False  # recording discrepancies is the point
    # Recording the same count again appends a second, identical record.
    assert stocktake.record_stocktake(store, "counter two", "NORTH", discrepancy_seen) == (
        discrepancy
    )

    refusals = [
        ("", "NORTH", north_seen, "blank"),
        ("x" * 121, "NORTH", north_seen, "too_long"),
        (42, "NORTH", north_seen, "blank"),
        ("counter", "NOWHERE", north_seen, "depot_not_found"),
        ("counter", "NORTH", ["NOPE-1"], "asset_not_found"),
        ("counter", "NORTH", [north_seen[0], north_seen[0]], "duplicate_asset"),
    ]
    for actor, depot_code, seen, code in refusals:
        with pytest.raises(KitwardError) as caught:
            stocktake.record_stocktake(store, actor, depot_code, seen)  # type: ignore[arg-type]
        assert caught.value.code == code

    rows = store.fetch_all(
        "SELECT id, actor, action, entity, entity_id, detail FROM audit_log ORDER BY id"
    )
    expected_rows = [
        {
            "id": row_id,
            "actor": actor,
            "action": "stocktake.record",
            "entity": "depot",
            "entity_id": depots["NORTH"]["id"],
            "detail": _detail(result),
        }
        for row_id, actor, result in [
            (1, "counter one", clean),
            (2, "counter two", discrepancy),
            (3, "counter two", discrepancy),
        ]
    ]
    assert rows == expected_rows
    # A 120-character actor is admitted, stripped, and recorded exactly.
    stocktake.record_stocktake(store, f" {'y' * 120} ", "EMPTY", [])
    last = store.fetch_one("SELECT actor, detail FROM audit_log ORDER BY id DESC LIMIT 1")
    assert last == {
        "actor": "y" * 120,
        "detail": "expected 0, seen 0, matched 0 (none), missing 0 (none), unexpected 0 (none)",
    }


def test_validation_precedence_law(store: Store) -> None:
    category_id = insert_category(store, "TOOL")
    north = insert_depot(store, "NORTH")
    south = insert_depot(store, "SOUTH")
    insert_asset(store, "GEN-1", north, category_id)
    insert_asset(store, "DRILL-1", south, category_id)
    before = _snapshot(store)
    fleet = stocktake.fleet_stocktake
    cases: list[tuple[Any, str, int]] = [
        # Depot shape, then existence, then the seen list itself.
        (lambda: stocktake.stocktake(store, "bad depot!", "GEN-1"), "bad_code", 2),
        (lambda: stocktake.stocktake(store, "  ", []), "blank", 2),
        (lambda: stocktake.stocktake(store, "D" * 65, []), "too_long", 2),
        (lambda: stocktake.stocktake(store, 42, []), "blank", 2),  # type: ignore[arg-type]
        (lambda: stocktake.stocktake(store, "WEST", "GEN-1"), "depot_not_found", 1),
        (lambda: stocktake.stocktake(store, "WEST", ["GEN-1", "GEN-1"]), "depot_not_found", 1),
        (lambda: stocktake.stocktake(store, "NORTH", "GEN-1"), "bad_codes", 2),
        (lambda: stocktake.stocktake(store, "NORTH", b"GEN-1"), "bad_codes", 2),
        (lambda: stocktake.stocktake(store, "NORTH", {"GEN-1"}), "bad_codes", 2),
        (lambda: stocktake.stocktake(store, "NORTH", {"GEN-1": 1}), "bad_codes", 2),
        (lambda: stocktake.stocktake(store, "NORTH", (c for c in ["GEN-1"])), "bad_codes", 2),
        (lambda: stocktake.stocktake(store, "NORTH", None), "bad_codes", 2),
        # Elements are judged in order, all of them before duplicates.
        (lambda: stocktake.stocktake(store, "NORTH", ["bad code!", ""]), "bad_code", 2),
        (lambda: stocktake.stocktake(store, "NORTH", ["", "bad code!"]), "blank", 2),
        (lambda: stocktake.stocktake(store, "NORTH", [42]), "blank", 2),
        (lambda: stocktake.stocktake(store, "NORTH", [True]), "blank", 2),
        (lambda: stocktake.stocktake(store, "NORTH", ["A" * 65]), "too_long", 2),
        (lambda: stocktake.stocktake(store, "NORTH", ["GEN-1", " GEN-1 ", "bad!"]), "bad_code", 2),
        # Duplicates (after stripping) beat unknown assets; codes are
        # case-sensitive, so a lower-case twin is simply unknown.
        (lambda: stocktake.stocktake(store, "NORTH", ["NOPE-1", " NOPE-1"]), "duplicate_asset", 2),
        (lambda: stocktake.stocktake(store, "NORTH", ["gen-1"]), "asset_not_found", 1),
        # Record: actor before depot before seen.
        (lambda: stocktake.record_stocktake(store, " ", "WEST", "x"), "blank", 2),
        (lambda: stocktake.record_stocktake(store, "counter", "WEST", "x"), "depot_not_found", 1),
        # Fleet: mapping shape, then each entry in insertion order
        # (depot shape, duplicate depot, that depot's seen list),
        # then cross-depot duplicates, then per-depot existence in
        # depot-code order.
        (lambda: fleet(store, ["NORTH"]), "bad_codes", 2),
        (lambda: fleet(store, "NORTH"), "bad_codes", 2),
        (lambda: fleet(store, None), "bad_codes", 2),
        (lambda: fleet(store, {42: []}), "blank", 2),
        (lambda: fleet(store, {"bad depot!": "x"}), "bad_code", 2),
        (lambda: fleet(store, {"WEST": ["bad!"]}), "bad_code", 2),
        (lambda: fleet(store, {"NORTH": [], " NORTH ": "x"}), "duplicate_depot", 2),
        (lambda: fleet(store, {"NORTH": ["bad!"], " NORTH ": []}), "bad_code", 2),
        (lambda: fleet(store, {"WEST": ["GEN-1"], "NORTH": ["GEN-1"]}), "duplicate_asset", 2),
        (lambda: fleet(store, {"NORTH": ["NOPE-1"], "SOUTH": ["NOPE-1"]}), "duplicate_asset", 2),
        (lambda: fleet(store, {"NORTH": ["NOPE-1"], "WEST": []}), "asset_not_found", 1),
        (lambda: fleet(store, {"WEST": ["NOPE-1"], "NORTH": []}), "depot_not_found", 1),
    ]
    for call, code, exit_status in cases:
        with pytest.raises(KitwardError) as caught:
            call()
        assert (caught.value.code, caught.value.exit_status) == (code, exit_status), code

    # Unknown assets are all named, in code order, in one refusal.
    with pytest.raises(KitwardError) as caught:
        stocktake.stocktake(store, "NORTH", ["ZZZ-9", "GEN-1", "AAA-1"])
    assert caught.value.code == "asset_not_found"
    assert caught.value.message == "no asset with code 'AAA-1', 'ZZZ-9'"
    assert _snapshot(store) == before  # every refusal wrote nothing


def test_current_register_law(store: Store) -> None:
    category_id = insert_category(store, "TOOL")
    north = insert_depot(store, "NORTH", name="North")
    south = insert_depot(store, "SOUTH", name="South")
    insert_asset(store, "GEN-1", north, category_id, name="Generator")
    insert_asset(store, "GEN-2", north, category_id, name="Generator two")
    assert stocktake.stocktake(store, "NORTH", ["GEN-1", "GEN-2"])["clean"] is True

    # Move, rename, retire, and deactivate: the next count follows the
    # register as it now stands, not as it stood at the last count.
    with store.transaction():
        store.connection.execute(
            "UPDATE assets SET depot_id = ?, name = 'Moved unit' WHERE code = 'GEN-1'", (south,)
        )
        store.connection.execute("UPDATE assets SET status = 'retired' WHERE code = 'GEN-2'")
        store.connection.execute("UPDATE depots SET name = 'North (renamed)', active = 0")
    result = stocktake.stocktake(store, "NORTH", ["GEN-1", "GEN-2"])
    assert result["depot_name"] == "North (renamed)"
    assert result["depot_active"] is False  # an inactive depot still counts
    assert result["expected"] == []
    assert [(e["code"], e["reason"], e["depot_code"]) for e in result["unexpected"]] == [
        ("GEN-1", "other_depot", "SOUTH"),
        ("GEN-2", "retired", "NORTH"),
    ]
    assert result["seen"][0]["name"] == "Moved unit"

    # A newly registered asset is missing until seen; a deleted asset
    # can no longer be seen at all.
    insert_asset(store, "GEN-3", north, category_id)
    assert [e["code"] for e in stocktake.stocktake(store, "NORTH", [])["missing"]] == ["GEN-3"]
    with store.transaction():
        store.connection.execute("DELETE FROM assets WHERE code = 'GEN-3'")
    with pytest.raises(KitwardError) as caught:
        stocktake.stocktake(store, "NORTH", ["GEN-3"])
    assert caught.value.code == "asset_not_found"


def test_cli_law(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "cli.db")
    with Store.open(db) as seeded:
        category_id = insert_category(seeded, "TOOL")
        north = insert_depot(seeded, "NORTH", name="North depot")
        south = insert_depot(seeded, "SOUTH", name="South depot")
        insert_asset(seeded, "GEN-1", north, category_id, name="Generator")
        insert_asset(seeded, "GEN-2", north, category_id, name="Generator two")
        insert_asset(seeded, "DRILL-1", south, category_id, name="Drill")
        expected_clean = stocktake.stocktake(seeded, "NORTH", ["GEN-1", "GEN-2"])

    code, document = run_cli_json(db, capsys, "stocktake", "show", "NORTH", "GEN-2", " GEN-1 ")
    assert (code, document) == (0, expected_clean)
    code, document = run_cli_json(db, capsys, "stocktake", "show", "NORTH", "GEN-1", "DRILL-1")
    assert code == 1  # discrepancies are a negative answer, not an error
    assert [e["code"] for e in document["missing"]] == ["GEN-2"]
    assert document["unexpected"][0]["reason"] == "other_depot"

    code, document = run_cli_json(db, capsys, "stocktake", "record", "NORTH", "GEN-1")
    assert code == 1
    assert document["recorded"] is True
    code, document = run_cli_json(db, capsys, "stocktake", "record", "SOUTH", "DRILL-1")
    assert (code, document["clean"], document["recorded"]) == (0, True, True)

    for args, status, error in [
        (("stocktake", "show", "NORTH", "NOPE-1"), 1, "asset_not_found"),
        (("stocktake", "show", "WEST"), 1, "depot_not_found"),
        (("stocktake", "show", "NORTH", "GEN-1", "GEN-1"), 2, "duplicate_asset"),
    ]:
        code, document = run_cli_json(db, capsys, *args)
        assert (code, document["error"], document["exit_status"]) == (status, error, status)

    complete_clean = write_json_file(
        tmp_path / "fleet.json", {"NORTH": ["GEN-1", "GEN-2"], "SOUTH": ["DRILL-1"]}
    )
    code, document = run_cli_json(db, capsys, "stocktake", "fleet", "--file", complete_clean)
    assert (code, document["complete"], document["clean"]) == (0, True, True)
    # Clean but incomplete, and complete but discrepant, both answer 1.
    partial = write_json_file(tmp_path / "partial.json", {"NORTH": ["GEN-1", "GEN-2"]})
    code, document = run_cli_json(db, capsys, "stocktake", "fleet", "--file", partial)
    assert (code, document["complete"], document["clean"]) == (1, False, True)
    assert document["uncounted_depots"] == ["SOUTH"]
    discrepant = write_json_file(
        tmp_path / "discrepant.json", {"NORTH": ["GEN-1"], "SOUTH": ["DRILL-1"]}
    )
    code, document = run_cli_json(db, capsys, "stocktake", "fleet", "--file", discrepant)
    assert (code, document["complete"], document["clean"]) == (1, True, False)
    twice = write_json_file(tmp_path / "twice.json", {"NORTH": ["GEN-1"], "SOUTH": ["GEN-1"]})
    code, document = run_cli_json(db, capsys, "stocktake", "fleet", "--file", twice)
    assert (code, document["error"]) == (2, "duplicate_asset")

    with Store.open(db) as reopened:
        actions = reopened.fetch_all("SELECT action FROM audit_log ORDER BY id")
    assert actions == [{"action": "stocktake.record"}, {"action": "stocktake.record"}]


def test_boundaries_and_large_counts(store: Store) -> None:
    # An empty register: a fleet count of nothing is complete and
    # clean; any single depot is simply not found.
    empty = stocktake.fleet_stocktake(store, {})
    assert (empty["complete"], empty["clean"], empty["uncounted_depots"]) == (True, True, [])
    with pytest.raises(KitwardError) as caught:
        stocktake.stocktake(store, "NORTH", [])
    assert caught.value.code == "depot_not_found"

    category_id = insert_category(store, "TOOL")
    depot_code = "D" * 64
    depot_id = insert_depot(store, depot_code)
    long_code = "A" * 64
    insert_asset(store, long_code, depot_id, category_id)
    codes = [long_code]
    for index in range(300):
        code = f"BULK-{index:03d}"
        insert_asset(store, code, depot_id, category_id)
        codes.append(code)

    # Tuples and other real sequences count; the whole shelf seen at
    # once (301 codes through one bound parameter) is clean and exact.
    result = stocktake.stocktake(store, depot_code, tuple(reversed(codes)))
    assert result["clean"] is True
    counts = (result["expected_count"], result["seen_count"], result["matched_count"])
    assert counts == (301, 301, 301)
    assert result["expected"][0]["code"] == long_code  # code order, not insert order

    class Seen(UserList[str]):
        pass

    assert stocktake.stocktake(store, depot_code, Seen(codes)) == result
    # A range is a sequence of non-codes, refused element by element.
    with pytest.raises(KitwardError) as caught:
        stocktake.stocktake(store, depot_code, range(3))  # type: ignore[arg-type]
    assert caught.value.code == "blank"
    # Absurd seen values refuse typed unrendered; corrupt names too.
    absurd = [lambda: stocktake.stocktake(store, depot_code, 10**5000), lambda: stocktake.fleet_stocktake(store, 10**5000), lambda: stocktake.stocktake(store, depot_code, {"x" * 5000: 1})]  # type: ignore[arg-type]  # noqa: E501  # fmt: skip
    for call in absurd:
        with pytest.raises(KitwardError) as caught:
            call()
        assert caught.value.code == "bad_codes" and len(caught.value.message) < 200
    for table, code_value in (("assets", long_code), ("depots", depot_code)):
        with store.transaction():
            store.connection.execute(f"UPDATE {table} SET name = ? WHERE code = ?", (b"\x00\xff", code_value))  # noqa: S608,E501  # fmt: skip
        with pytest.raises(KitwardError) as caught:
            stocktake.stocktake(store, depot_code, [])
        assert caught.value.code == "bad_stocktake"
        with store.transaction():
            store.connection.execute(f"UPDATE {table} SET name = 'Restored' WHERE code = ?", (code_value,))  # noqa: S608,E501  # fmt: skip
