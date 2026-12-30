"""Property laws for table export, against first-principles models."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import csv
import io
import json
import random
from typing import Any

from conftest import (
    insert_asset,
    insert_category,
    insert_depot,
    insert_returned_rental,
    raises_code,
)
from kitward.errors import ValidationError
from kitward.store import Store
from kitward.transfer_io import EXPORTABLE, export_csv, export_json, export_records

T = "2026-01-01T00:00:00Z"
T2 = "2026-02-03T04:05:06Z"
MAX_INT = 2**63 - 1
CUSTOMER_COLUMNS = "id code name contact credit_limit_cents blocked created_at"
# Hourly bands (migration 15) export after the daily rate; the insert
# columns name them too so seeded values travel through the export.
ASSET_COLUMNS = (
    "id code name category_id depot_id serial daily_rate_cents hourly_rate_cents "
    "half_day_rate_cents minimum_hours deposit_cents "
    "replacement_cents meter_hours service_interval_hours last_service_meter status created_at"
)


def _formula_like(value: str) -> bool:
    """The documented spreadsheet-formula shape of a text cell."""
    stripped = value.lstrip(" \t\r\n")
    return bool(value) and (value[0] in "\t\r" or (bool(stripped) and stripped[0] in "=+-@"))


def _cell(value: Any) -> str:
    """The documented CSV cell: null empty, formula text apostrophe-prefixed."""
    if value is None:
        return ""
    if (
        isinstance(value, str)
        and value
        and (_formula_like(value) or _formula_like(value.lstrip("'")))
    ):
        return "'" + value
    return str(value)


def _unescape(cell: str) -> str:
    """Remove exactly the one prefix export adds, when it added one."""
    return cell[1:] if cell.startswith("'") and _formula_like(cell.lstrip("'")) else cell


def _read_csv(text: str, *, as_dict: bool = False) -> list[Any]:
    """Read exported CSV on every Python: 3.10's csv reader refuses
    any line holding a NUL byte, so swap it for a private-use
    character absent from the text and swap it back in each cell.
    The cells asserted on are exactly the exported ones."""
    sentinel = ""
    if "\x00" in text:
        sentinel = next(chr(c) for c in range(0xE000, 0xF900) if chr(c) not in text)
        text = text.replace("\x00", sentinel)
    reader = csv.DictReader(io.StringIO(text)) if as_dict else csv.reader(io.StringIO(text))
    rows = list(reader)
    if sentinel:
        if as_dict:
            rows = [
                {
                    k: v.replace(sentinel, "\x00") if isinstance(v, str) else v
                    for k, v in row.items()
                }
                for row in rows
            ]
        else:
            rows = [[cell.replace(sentinel, "\x00") for cell in row] for row in rows]
    return rows


def _snapshot(store: Store) -> tuple[Any, ...]:
    names = store.fetch_all("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
    return tuple(
        store.fetch_all(f"SELECT * FROM {row['name']} ORDER BY rowid")  # noqa: S608
        for row in names
    )


def _insert(store: Store, table: str, columns: str, rows: list[tuple[Any, ...]]) -> None:
    marks = ", ".join("?" * len(columns.split()))
    sql = f"INSERT INTO {table}({columns.replace(' ', ', ')}) VALUES ({marks})"  # noqa: S608
    store.connection.executemany(sql, rows)


def _assert_formats(store: Store, table: str, expected: list[dict[str, Any]]) -> None:
    """Records, JSON, and CSV all carry the model exactly, deterministically."""
    columns = list(EXPORTABLE[table])
    records = export_records(store, table)
    assert records == expected
    assert [list(record) for record in records] == [columns] * len(expected)
    assert [record["id"] for record in records] == sorted(record["id"] for record in expected)
    text = export_json(store, table)
    assert json.loads(text) == expected
    pairs = json.loads(text, object_pairs_hook=lambda items: items)
    assert [[key for key, _ in row] for row in pairs] == [columns] * len(expected)
    assert text.endswith("\n") and not text.endswith("\n\n")
    csv_text = export_csv(store, table)
    rows = _read_csv(csv_text)
    assert rows[0] == columns
    assert rows[1:] == [[_cell(record[column]) for column in columns] for record in expected]
    assert export_json(store, table) == text
    assert export_csv(store, table) == csv_text
    assert export_records(store, table) == records


def _seed_world(store: Store) -> dict[str, list[dict[str, Any]]]:
    """Every exportable table, ids inserted out of order, hostile text included.

    Insert columns follow export order for every table but assets, whose
    register ids export as codes; the model is the inserted rows sorted
    by id, with the asset projection written out in full.
    """
    rows_by_table: dict[str, list[tuple[Any, ...]]] = {
        "depots": [
            (20, "SOUTH", "South", "", 0, T2),
            (10, "NORTH", "=North, main", "1 Yard\nBay 2", 1, T),
        ],
        "categories": [(7, "POWER", "Power", T2), (3, "TOOLS", "Tools", T)],
        "customers": [
            (9, "BETA", "-Beta", "  padded  ", 0, 1, T2),
            (4, "ACME", "Acme é", "''@example.test", MAX_INT, 0, T),
        ],
        "assets": [
            (
                50,
                "GEN-1",
                "Generator",
                3,
                10,
                "=SN,1",
                10000,
                3000,
                6000,
                2,
                50000,
                900000,
                120,
                None,
                100,
                "maintenance",
                T,
            ),
            (40, "SAW-1", "Saw", 7, 20, "", 0, None, None, None, 0, 0, 0, 250, 0, "retired", T2),
        ],
        "kits": [(8, "POWER-KIT", "Power kit", T), (2, "EMPTY-KIT", "Empty", T2)],
        "reservations": [
            (30, 4, T, T2, "fulfilled", 100001, 50000, "=note\nline", T),
            (25, 9, T, T2, "draft", 0, 0, "", T2),
        ],
        "rentals": [(31, 30, T, T2, None, "out", 50000, T), (26, 25, T, T2, T2, "returned", 0, T2)],
        "charges": [
            (90, 31, "damage", -101, "", T2),
            (80, 31, "rental", 100001, "hire", T),
            (85, 26, "other", 0, "@credit", T),
        ],
        "payments": [
            (70, 4, 31, "refund", 5000, "=card", "deposit refund", T2),
            (65, 9, None, "payment", 777, "", "", T),
        ],
        "maintenance_orders": [
            (55, 50, "service", T, T2, "scheduled", 7500, None, "annual", T),
            (52, 40, "repair", T, T2, "done", 0, 120, "", T2),
        ],
        "inspections": [(61, 50, 31, "fail", 2500, "chuck", T2), (60, 40, None, "pass", 0, "", T)],
        "transfers": [
            (71, 50, 10, 20, T, T2, "planned", "", T),
            (69, 40, 20, 10, T, T2, "received", "+moved", T2),
        ],
        "audit_log": [
            (99, "=op", "create", "asset", None, "x,y", T2),
            (90, "op", "import", "customer", 4, "", T),
        ],
        "waitlist_entries": [
            (81, 9, 50, T, T2, "waiting", "please", T),
            (80, 4, 40, T, T2, "promoted", "", T2),
        ],
        "notifications": [(91, 4, "=alert", "line1\nline2", T, None), (90, 9, "info", "", T2, T2)],
        # Consumables joined the allowlist with their register/sales.
        "consumables": [
            (12, "FUEL", "Fuel", "litre", 7500, 40, 1, T),
            (11, "OIL", "Oil", "each", 0, 0, 0, T2),
        ],
        "consumable_sales": [
            (22, 12, 2, 7500, 15000, "account", 4, 31, 85, "", "=sale", T),
            (21, 11, 1, 0, 0, "cash", None, None, None, "cash", "", T2),
        ],
    }
    for table, rows in rows_by_table.items():
        columns = ASSET_COLUMNS if table == "assets" else " ".join(EXPORTABLE[table])
        _insert(store, table, columns, rows)
    _insert(store, "kit_items", "kit_id asset_id", [(8, 50), (8, 40)])
    store.connection.commit()
    expected = {
        table: [dict(zip(EXPORTABLE[table], row, strict=True)) for row in sorted(rows)]
        for table, rows in rows_by_table.items()
    }
    asset_rows = [
        (
            40,
            "SAW-1",
            "Saw",
            "POWER",
            "SOUTH",
            "",
            0,
            None,
            None,
            None,
            0,
            0,
            0,
            250,
            0,
            "retired",
            T2,
        ),
        (
            50,
            "GEN-1",
            "Generator",
            "TOOLS",
            "NORTH",
            "=SN,1",
            10000,
            3000,
            6000,
            2,
            50000,
            900000,
            120,
            None,
            100,
            "maintenance",
            T,
        ),
    ]
    expected["assets"] = [dict(zip(EXPORTABLE["assets"], row, strict=True)) for row in asset_rows]
    return expected


def test_every_table_matches_model_in_both_formats(store: Store) -> None:
    expected = _seed_world(store)
    assert set(expected) == set(EXPORTABLE)
    before = _snapshot(store)
    for table in EXPORTABLE:
        _assert_formats(store, table, expected[table])
    # Export is a pure read: every table, audit included, is untouched,
    # and non-allowlisted rows (kit_items) never leak into any output.
    assert _snapshot(store) == before
    assert "kit_items" not in export_json(store, "kits")
    # Unicode travels unescaped in JSON; null and empty stay distinct
    # there even though both are empty CSV cells.
    assert "Acme é" in export_json(store, "customers")
    assert json.loads(export_json(store, "rentals"))[1]["returned_at"] is None
    rows = _read_csv(export_csv(store, "rentals"))
    assert rows[2][rows[0].index("returned_at")] == ""


def test_formula_neutralisation_matrix(store: Store) -> None:
    stored_cases = [
        *["=2+5", "+2+5", "-2+5", "@SUM(A1:A9)", "=", "+", "-", "@", "-5", " -5", " =x"],
        *["\t=x", "\r=x", "\n=x", " \t\r\n@x", "\tx", "\rx", "\t", "\r", "'=x", "''=x"],
        *["'''@x", "'-5", "'ordinary", "''ordinary", "'", "''", "", " ", " \t", "\n", "\n x"],
        *["a=b", "Ordinary - name", "|calc", "%calc", "#calc", "!calc", "~calc", ";calc"],
        *["é=x", "\x00=x", '=x,y"z\nw'],
    ]
    # Spot values pinned literally; the rest follow the documented model.
    known = {
        "=2+5": "'=2+5",
        "''=x": "'''=x",
        "\t": "'\t",
        "\n x": "\n x",
        "'ordinary": "'ordinary",
        "": "",
        "|calc": "|calc",
        "-5": "'-5",
    }
    _insert(
        store,
        "customers",
        CUSTOMER_COLUMNS,
        [(i + 1, f"M{i:02d}", stored, stored, 0, 0, T) for i, stored in enumerate(stored_cases)],
    )
    store.connection.commit()
    # JSON and records carry the stored text exactly; only CSV prefixes.
    assert [row["name"] for row in export_records(store, "customers")] == stored_cases
    assert [row["name"] for row in json.loads(export_json(store, "customers"))] == stored_cases
    rows = _read_csv(export_csv(store, "customers"), as_dict=True)
    cells = {}
    for stored, row in zip(stored_cases, rows, strict=True):
        assert row["name"] == _cell(stored), stored
        assert row["contact"] == _cell(stored), stored
        # No exported cell can be read as a formula, and removing the
        # one added prefix restores every stored value exactly.
        assert not _formula_like(row["name"]), stored
        assert _unescape(row["name"]) == stored
        cells[stored] = row["name"]
    assert {stored: cells[stored] for stored in known} == known


def test_seeded_random_text_and_money_round_trip(store: Store) -> None:
    rng = random.Random(20261226)
    fragments = [
        "=",
        "+",
        "-",
        "@",
        "'",
        " ",
        "\t",
        ",",
        '"',
        "\n",
        "\r",
        "é",
        "a",
        "Z",
        "0",
        "|",
        "%",
        "#",
        "cmd",
        "SUM(A1)",
        "",
    ]
    inserts: list[tuple[Any, ...]] = []
    for index in range(240):
        name = "".join(rng.choice(fragments) for _ in range(rng.randrange(7)))
        contact = "".join(rng.choice(fragments) for _ in range(rng.randrange(5)))
        credit = rng.choice([0, 1, 999, 10**14, MAX_INT])
        inserts.append((index + 1, f"C-{index:03d}", name, contact, credit, rng.randrange(2), T))
    _insert(store, "customers", CUSTOMER_COLUMNS, inserts)
    customers = [dict(zip(EXPORTABLE["customers"], row, strict=True)) for row in inserts]
    depot = insert_depot(store, "NORTH")
    asset = insert_asset(store, "GEN-1", depot, insert_category(store, "TOOLS"))
    insert_returned_rental(store, 1, 1, [asset], checked_out_at=T, due_at=T2, deposit_held_cents=0)
    charge_inserts: list[tuple[Any, ...]] = []
    for index in range(120):
        amount = rng.choice([0, 1, -1, -999, 100001, MAX_INT, -(2**63)])
        note = "".join(rng.choice(fragments) for _ in range(rng.randrange(5)))
        charge_inserts.append((index + 1, 1, "other", amount, note, T))
    charges = [dict(zip(EXPORTABLE["charges"], row, strict=True)) for row in charge_inserts]
    rng.shuffle(charge_inserts)  # insertion order must not matter
    _insert(store, "charges", "id rental_id kind amount_cents note created_at", charge_inserts)
    store.connection.commit()
    names = [row["name"] for row in customers]
    assert sum(_formula_like(name) for name in names) >= 20
    assert sum("\n" in name for name in names) >= 10
    assert sum('"' in name or "," in name for name in names) >= 10
    assert sum(name.startswith("'") for name in names) >= 3
    assert sum(row["amount_cents"] < 0 for row in charges) >= 10
    _assert_formats(store, "customers", customers)
    _assert_formats(store, "charges", charges)
    # Negative amounts are numbers, never prefixed, however large.
    rows = _read_csv(export_csv(store, "charges"), as_dict=True)
    assert [row["amount_cents"] for row in rows] == [str(row["amount_cents"]) for row in charges]


def test_allowlist_is_exact_and_refusals_are_typed(store: Store) -> None:
    literal = {
        "depots": "id code name address active created_at",
        "customers": "id code name contact credit_limit_cents blocked created_at",
        "categories": "id code name created_at",
        "assets": "id code name category_code depot_code serial daily_rate_cents "
        "hourly_rate_cents half_day_rate_cents minimum_hours deposit_cents "
        "replacement_cents meter_hours service_interval_hours last_service_meter status "
        "created_at",
        "kits": "id code name created_at",
        "reservations": "id customer_id starts_at ends_at status quoted_cents deposit_cents "
        "note created_at",
        "rentals": "id reservation_id checked_out_at due_at returned_at status "
        "deposit_held_cents created_at",
        "charges": "id rental_id kind amount_cents note created_at",
        "payments": "id customer_id rental_id kind amount_cents method note created_at",
        "maintenance_orders": "id asset_id kind starts_at ends_at status cost_cents "
        "meter_at_service note created_at",
        "inspections": "id asset_id rental_id result damage_cents note created_at",
        "transfers": "id asset_id from_depot_id to_depot_id starts_at ends_at status note "
        "created_at",
        "audit_log": "id actor action entity entity_id detail created_at",
        "waitlist_entries": "id customer_id asset_id starts_at ends_at status note created_at",
        "notifications": "id customer_id kind message created_at read_at",
        "consumables": "id code name unit price_cents stock_qty active created_at",
        "consumable_sales": "id consumable_id quantity unit_price_cents total_cents settlement "
        "customer_id rental_id charge_id method note created_at",
    }
    assert {table: tuple(columns.split()) for table, columns in literal.items()} == EXPORTABLE
    assert list(EXPORTABLE) == list(literal)
    _insert(store, "customers", CUSTOMER_COLUMNS, [(1, "ACME", "Acme", "", 0, 0, T)])
    store.connection.commit()
    before = _snapshot(store)
    # Real tables that are not allowlisted never export; near misses and
    # injection shapes are not the allowlisted name; non-text values
    # refuse typed, however hostile or unhashable.
    refused: list[Any] = [
        *["kit_items", "reservation_lines", "deliveries", "claims", "vendors", "purchase_orders"],
        *[
            "purchase_order_lines",
            "operators",
            "service_plans",
            "meter_readings",
            "schema_migrations",
        ],
        *["Assets", " assets", "assets ", "asset", "", "assets; DROP TABLE assets", "assets--"],
        *["customers WHERE 1=1", None, 7, True, 1.5, b"assets", ["assets"], {"assets"}],
        *[{"table": "assets"}, 10**5000],
    ]
    allowed = f"table cannot be exported; allowed: {', '.join(sorted(EXPORTABLE))}"
    for table in refused:
        for export in (export_records, export_csv, export_json):
            with raises_code(ValidationError, "unknown_table") as caught:
                export(store, table)
            # The offender is never rendered into the refusal.
            assert caught.value.message == allowed
            assert len(caught.value.message) < 400
    assert _snapshot(store) == before
    assert [row["code"] for row in export_records(store, "customers")] == ["ACME"]


def test_empty_store_exports_header_and_empty_array(store: Store) -> None:
    before = _snapshot(store)
    for table, columns in EXPORTABLE.items():
        assert export_records(store, table) == []
        assert export_json(store, table) == "[]\n"
        assert export_csv(store, table) == ",".join(columns) + "\n"
    assert _snapshot(store) == before


def test_asset_codes_are_current_register_values(store: Store) -> None:
    _insert(
        store,
        "depots",
        "id code name address active created_at",
        [(1, "NORTH", "North", "", 1, T), (2, "SOUTH", "South", "", 1, T)],
    )
    _insert(
        store,
        "categories",
        "id code name created_at",
        [(1, "TOOLS", "Tools", T), (2, "POWER", "Power", T)],
    )
    _insert(
        store,
        "assets",
        ASSET_COLUMNS,
        [
            (
                1,
                "GEN-1",
                "Generator",
                1,
                1,
                "",
                1000,
                None,
                None,
                None,
                5000,
                20000,
                0,
                None,
                0,
                "available",
                T,
            ),
            (
                2,
                "SAW-1",
                "Saw",
                1,
                1,
                "",
                1000,
                None,
                None,
                None,
                5000,
                20000,
                0,
                None,
                0,
                "available",
                T,
            ),
        ],
    )
    store.connection.commit()
    rows = export_records(store, "assets")
    assert [(row["category_code"], row["depot_code"]) for row in rows] == [
        ("TOOLS", "NORTH"),
        ("TOOLS", "NORTH"),
    ]
    assert all("category_id" not in row and "depot_id" not in row for row in rows)
    # Moving the asset and renaming its registers is reflected at once;
    # the untouched asset keeps the original codes.
    store.connection.execute("UPDATE assets SET category_id = 2, depot_id = 2 WHERE id = 1")
    store.connection.execute("UPDATE depots SET code = 'SOUTHWEST' WHERE id = 2")
    store.connection.execute("UPDATE categories SET code = 'POWERTOOLS' WHERE id = 2")
    store.connection.commit()
    rows = export_records(store, "assets")
    assert [(row["code"], row["category_code"], row["depot_code"]) for row in rows] == [
        ("GEN-1", "POWERTOOLS", "SOUTHWEST"),
        ("SAW-1", "TOOLS", "NORTH"),
    ]


def test_returned_records_are_copies_and_export_is_fresh(store: Store) -> None:
    _insert(
        store,
        "customers",
        CUSTOMER_COLUMNS,
        [(2, "BETA", "Beta", "", 0, 0, T), (1, "ACME", "Acme", "", 0, 0, T)],
    )
    store.connection.commit()
    records = export_records(store, "customers")
    records[0]["name"] = "MUTATED"
    records.append({"id": 99})
    fresh = export_records(store, "customers")
    assert [row["code"] for row in fresh] == ["ACME", "BETA"]
    assert fresh[0]["name"] == "Acme"
    # Inserts and deletions show immediately; id gaps are preserved.
    _insert(store, "customers", CUSTOMER_COLUMNS, [(3, "GAMMA", "Gamma", "", 0, 0, T)])
    store.connection.execute("DELETE FROM customers WHERE id = 1")
    store.connection.commit()
    assert [row["id"] for row in export_records(store, "customers")] == [2, 3]
    assert [row["id"] for row in json.loads(export_json(store, "customers"))] == [2, 3]
    rows = _read_csv(export_csv(store, "customers"), as_dict=True)
    assert [row["code"] for row in rows] == ["BETA", "GAMMA"]


def test_csv_golden_quoting_and_line_endings(store: Store) -> None:
    _insert(
        store,
        "customers",
        CUSTOMER_COLUMNS,
        [
            (1, "ACME", 'Acme, "Builders"\nline2', "", 0, 0, T),
            (2, "BETA", "", "=call", 500, 1, T),
            (3, "PLAIN", "No quoting needed", "a;b", 7, 0, T),
        ],
    )
    _insert(
        store,
        "notifications",
        "id customer_id kind message created_at read_at",
        [(1, 1, "info", "", T, None)],
    )
    store.connection.commit()
    text = export_csv(store, "customers")
    assert text == (
        "id,code,name,contact,credit_limit_cents,blocked,created_at\n"
        '1,ACME,"Acme, ""Builders""\nline2",,0,0,2026-01-01T00:00:00Z\n'
        "2,BETA,,'=call,500,1,2026-01-01T00:00:00Z\n"
        "3,PLAIN,No quoting needed,a;b,7,0,2026-01-01T00:00:00Z\n"
    )
    assert "\r" not in text
    # Empty text and null are both empty CSV cells, distinct in JSON.
    assert export_csv(store, "notifications") == (
        "id,customer_id,kind,message,created_at,read_at\n1,1,info,,2026-01-01T00:00:00Z,\n"
    )
    assert json.loads(export_json(store, "notifications")) == [
        {"id": 1, "customer_id": 1, "kind": "info", "message": "", "created_at": T, "read_at": None}
    ]
