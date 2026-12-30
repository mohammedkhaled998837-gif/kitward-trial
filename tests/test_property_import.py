"""Property laws for registry import, against first-principles models."""

# ruff: noqa: S311 -- seeded generators produce test cases, not secrets
from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from conftest import audit_count, insert_category, insert_customer, insert_depot, raises_code
from kitward.errors import ValidationError
from kitward.importing import MAX_IMPORT_ROWS, import_records, parse_import_text
from kitward.ledger import MAX_AMOUNT_CENTS
from kitward.store import Store
from kitward.transfer_io import export_csv, export_json, export_records

TABLES = ("depots", "customers", "categories", "assets")
CREATED = "2026-01-05T09:00:00Z"


def snapshot(store: Store) -> tuple[Any, ...]:
    return (
        *(export_records(store, table) for table in TABLES),
        store.fetch_all("SELECT * FROM audit_log ORDER BY id"),
    )


def rows(keys: str, *values: tuple[Any, ...]) -> list[dict[str, Any]]:
    return [dict(zip(keys.split(), value, strict=True)) for value in values]


def errors_of(result: dict[str, Any]) -> list[tuple[int, str]]:
    assert all(error["message"] for error in result["errors"])
    return [(error["row"], error["code"]) for error in result["errors"]]


def test_seeded_customer_batch_agrees_with_model(store: Store) -> None:
    insert_customer(store, "ACME")
    rng = random.Random(20261226)
    kinds = ["valid"] * 6 + ["dup_existing", "dup_batch", "unknown", "bad_money"]
    kinds += ["missing_name", "blank_name", "bad_code", "bad_flag", "bad_time"]
    kinds += ["bad_contact", "long_name", "missing_code", "bad_id"]
    flags = [(True, 1), (0, 0), ("true", 1), (" FALSE ", 0), (None, 0), ("", 0), (1, 1), (False, 0)]
    instants = [("2026-01-05T09:00:00Z", CREATED), ("2026-01-05T14:30:00+05:30", CREATED)]
    instants += [("2026-01-04T21:00:00-12:00", CREATED)]
    instants += [("2026-06-01T00:00:00+14:00", "2026-05-31T10:00:00Z")]
    records: list[dict[str, Any]] = []
    expected: list[dict[str, Any]] = []
    expected_errors: list[tuple[int, str]] = []
    counts: dict[str, int] = {}
    for index in range(140):
        kind = rng.choice(kinds)
        if kind == "dup_batch" and not expected:
            kind = "valid"
        counts[kind] = counts.get(kind, 0) + 1
        code = f"CUST-{index:03d}"
        row: dict[str, Any] = {"code": code, "name": f" Customer {index} "}
        error: str | None = None
        if kind == "valid":
            flag, blocked = flags[index % len(flags)]
            given, created = instants[index % len(instants)]
            credit = rng.choice([0, 1, 999, 500_000, MAX_AMOUNT_CENTS])
            row.update(
                id=rng.choice([None, "", 999_999, " 42 "]),
                contact=f" contact-{index}@example.test ",
                credit_limit_cents=credit,
                blocked=flag,
                created_at=given,
            )
            expected += rows(
                "code name contact credit_limit_cents blocked created_at",
                (
                    code,
                    f"Customer {index}",
                    f"contact-{index}@example.test",
                    credit,
                    blocked,
                    created,
                ),
            )
        else:
            mutation, error = {
                "dup_existing": ({"code": " ACME "}, "duplicate_code"),
                "dup_batch": (
                    {"code": f" {expected[0]['code'] if expected else code} "},
                    "duplicate_code",
                ),
                "unknown": ({"surprise": True}, "unknown_field"),
                "bad_money": (
                    {"credit_limit_cents": rng.choice([-1, 1.5, True, "100", None])},
                    "bad_money",
                ),
                "missing_name": ({"name": rng.choice(["", None])}, "missing_field"),
                "blank_name": ({"name": "   "}, "blank"),
                "bad_code": ({"code": rng.choice(["-BAD", "has space", "éclair"])}, "bad_code"),
                # credit_limit is required (README: missing is refused,
                # write 0 for no limit) and judged before blocked, so
                # state it here or missing_field would mask bad_flag.
                "bad_flag": (
                    {"blocked": rng.choice([2, "yes", 1.0]), "credit_limit_cents": 0},
                    "bad_flag",
                ),
                "bad_time": (
                    {
                        "created_at": rng.choice(
                            ["2026-01-05T09:00:00", "2026-01-05T09:00:00.5Z", "2026-01-05", 7]
                        )
                    },
                    "bad_time",
                ),
                "bad_contact": ({"contact": rng.choice([7, ["x"]])}, "bad_text"),
                "long_name": ({"name": "x" * 201}, "too_long"),
                "missing_code": ({}, "missing_field"),
                "bad_id": ({"id": rng.choice([0, -1, 1.5, True, "x"])}, "bad_int"),
            }[kind]
            row.update(mutation)
            if kind == "missing_code":
                del row["code"]
        records.append(row)
        if error is not None:
            expected_errors.append((index + 1, error))

    result = import_records(store, " importer ", "customers", records)
    assert result["imported"] == len(expected)
    assert errors_of(result) == expected_errors
    assert result["imported"] + len(result["errors"]) == len(records)
    assert all(counts[kind] >= 2 for kind in set(kinds))
    exported = export_records(store, "customers")[1:]
    assert [{key: row[key] for key in expected[0]} for row in exported] == expected
    ids = [row["id"] for row in exported]
    assert ids == sorted(ids) and len(set(ids)) == len(ids) and 999_999 not in ids
    audit = store.fetch_all("SELECT actor, action, entity, detail FROM audit_log ORDER BY id")
    details = [("importer", "import", "customer", f"imported {row['code']}") for row in expected]
    assert audit == rows("actor action entity detail", *details)


def test_seeded_asset_batch_agrees_with_model(store: Store) -> None:
    insert_depot(store, "NORTH")
    insert_depot(store, "SOUTH")
    insert_category(store, "TOOLS")
    insert_category(store, "POWER")
    rng = random.Random(20261227)
    kinds = ["valid"] * 6 + ["unknown_category", "unknown_depot", "bad_status"]
    kinds += ["bad_meter", "bad_interval", "bad_money", "duplicate", "unknown"]
    kinds += ["missing_money", "bad_serial", "long_serial"]
    statuses = ["available", "maintenance", "retired", "lost", None, ""]
    records: list[dict[str, Any]] = []
    expected: list[dict[str, Any]] = []
    expected_errors: list[tuple[int, str]] = []
    counts: dict[str, int] = {}
    for index in range(110):
        kind = rng.choice(kinds)
        if kind == "duplicate" and not expected:
            kind = "valid"
        counts[kind] = counts.get(kind, 0) + 1
        code = f"ASSET-{index:03d}"
        row = rows(
            "code name category_code depot_code daily_rate_cents deposit_cents "
            "replacement_cents created_at",
            (
                code,
                f" Asset {index} ",
                rng.choice(["TOOLS", "POWER"]),
                rng.choice(["NORTH", "SOUTH"]),
                rng.choice([0, 1000, MAX_AMOUNT_CENTS]),
                rng.choice([0, 5000]),
                rng.choice([0, 20_000]),
                "2026-01-05T14:30:00+05:30",
            ),
        )[0]
        error: str | None = None
        if kind == "valid":
            meter = rng.choice([0, 42, 10_000])
            status = statuses[index % len(statuses)]
            interval = rng.choice([None, "", 1, 250])
            row.update(
                serial=f" SN-{index} ",
                meter_hours=meter,
                service_interval_hours=interval,
                last_service_meter=rng.choice([0, meter]),
                status=status,
            )
            expected += rows(
                "code name category_code depot_code serial daily_rate_cents deposit_cents "
                "replacement_cents meter_hours service_interval_hours last_service_meter "
                "status created_at",
                (
                    code,
                    f"Asset {index}",
                    row["category_code"],
                    row["depot_code"],
                    f"SN-{index}",
                    row["daily_rate_cents"],
                    row["deposit_cents"],
                    row["replacement_cents"],
                    meter,
                    None if interval in (None, "") else interval,
                    row["last_service_meter"],
                    status or "available",
                    CREATED,
                ),
            )
        else:
            # A null daily_rate is bad_money ("write an amount rather
            # than leaving it empty"); only a blank string is the
            # missing_field case. Pick the value first so the model
            # expects the exact code for each.
            missing_rate = rng.choice([None, ""])
            mutation, error = {
                "unknown_category": ({"category_code": "GHOST"}, "unknown_category"),
                "unknown_depot": ({"depot_code": "GHOST"}, "unknown_depot"),
                "bad_status": ({"status": rng.choice(["floating", 0, False])}, "bad_choice"),
                "bad_meter": ({"meter_hours": 10, "last_service_meter": 11}, "bad_meter"),
                "bad_interval": (
                    {"service_interval_hours": rng.choice([0, -1, 1.5, True])},
                    "bad_int",
                ),
                "bad_money": ({"deposit_cents": rng.choice([-1, "5000", 2.5])}, "bad_money"),
                "duplicate": (
                    {"code": expected[0]["code"] if expected else code},
                    "duplicate_code",
                ),
                "unknown": ({"surprise": 1}, "unknown_field"),
                "missing_money": (
                    {"daily_rate_cents": missing_rate},
                    "bad_money" if missing_rate is None else "missing_field",
                ),
                "bad_serial": ({"serial": 7}, "bad_text"),
                "long_serial": ({"serial": "x" * 121}, "too_long"),
            }[kind]
            row.update(mutation)
        records.append(row)
        if error is not None:
            expected_errors.append((index + 1, error))

    result = import_records(store, "importer", "assets", records)
    assert result["imported"] == len(expected)
    assert errors_of(result) == expected_errors
    assert all(counts[kind] >= 2 for kind in set(kinds))
    exported = export_records(store, "assets")
    assert [{key: row[key] for key in expected[0]} for row in exported] == expected
    assert audit_count(store) == len(expected)


def _seed_source(store: Store) -> None:
    asset_keys = (
        "code name category_code depot_code serial daily_rate_cents deposit_cents "
        "replacement_cents meter_hours service_interval_hours last_service_meter "
        "status created_at"
    )
    batches = {
        "depots": rows(
            "code name address active created_at",
            ("NORTH", '=North, "main"', "1 Yard\nBay 2", 1, CREATED),
            ("SOUTH", "'@South", "", 0, CREATED),
        ),
        "customers": rows(
            "code name contact credit_limit_cents blocked created_at",
            ("ACME", "+Acme Builders", "''@example.test", 500_000, 0, CREATED),
            ("BETA", "-Beta", "\t=call", 0, 1, CREATED),
        ),
        "categories": rows("code name created_at", ("TOOLS", "Tools", CREATED)),
        "assets": rows(
            asset_keys,
            (
                *("GEN-1", "Generator", "TOOLS", "NORTH", "SN-1", 10_000, 50_000),
                900_000,
                120,
                250,
                100,
                "maintenance",
                CREATED,
            ),
            ("SAW-1", "Saw", "TOOLS", "SOUTH", "", 0, 0, 0, 0, None, 0, "retired", CREATED),
        ),
    }
    for table in TABLES:
        assert import_records(store, "seed", table, batches[table])["errors"] == []


def test_round_trip_and_reimport_idempotence(store: Store, tmp_path: Path) -> None:
    _seed_source(store)
    for label, render, fmt in (
        ("json", export_json, "json"),
        ("csv", export_csv, "csv"),
    ):
        with Store.open(tmp_path / f"{label}.db") as fresh:
            # Assets cannot land before their register references exist:
            # category is judged before depot, and nothing is written.
            assets = parse_import_text(render(store, "assets"), fmt)
            before = snapshot(fresh)
            result = import_records(fresh, "importer", "assets", assets)
            assert result["imported"] == 0
            assert errors_of(result) == [(1, "unknown_category"), (2, "unknown_category")]
            assert snapshot(fresh) == before
            for table in TABLES:
                records = parse_import_text(render(store, table), fmt)
                result = import_records(fresh, "importer", table, records)
                assert result == {"imported": len(records), "errors": []}, table
                assert export_records(fresh, table) == export_records(store, table)
            # Re-importing the same file is a pure duplicate report:
            # zero imported, every row numbered, state byte-identical.
            for table in TABLES:
                records = parse_import_text(render(store, table), fmt)
                before = snapshot(fresh)
                result = import_records(fresh, "importer", table, records)
                assert result["imported"] == 0
                assert errors_of(result) == [
                    (row, "duplicate_code") for row in range(1, len(records) + 1)
                ]
                assert snapshot(fresh) == before


def test_validation_precedence_with_stacked_faults(store: Store) -> None:
    insert_depot(store, "NORTH")
    insert_category(store, "TOOLS")
    insert_customer(store, "ACME")
    asset = rows(
        "code name category_code depot_code daily_rate_cents deposit_cents replacement_cents",
        ("GEN-1", "Generator", "TOOLS", "NORTH", 1000, 5000, 20_000),
    )[0]
    cust = {"code": "NEW", "name": "New"}
    cases: list[tuple[str, dict[str, Any], str]] = [
        # Shared order: unknown field, exported id, code, duplicate,
        # name, created_at, then table fields in declaration order.
        ("customers", {"surprise": 1, "id": 0}, "unknown_field"),
        ("customers", {"id": 0}, "bad_int"),
        ("customers", {"code": "-BAD", "name": ""}, "bad_code"),
        ("customers", {"code": "ACME", "name": "", "credit_limit_cents": -1}, "duplicate_code"),
        ("customers", {**cust, "name": " ", "created_at": "junk"}, "blank"),
        ("customers", {**cust, "created_at": "junk", "contact": 7}, "bad_time"),
        ("customers", {**cust, "contact": 7, "credit_limit_cents": -1}, "bad_text"),
        ("customers", {**cust, "credit_limit_cents": -1, "blocked": 2}, "bad_money"),
        ("depots", {"code": "EAST", "name": "East", "address": 7, "active": 2}, "bad_text"),
        ("depots", {"code": "EAST", "name": "East", "active": 2}, "bad_flag"),
        # Assets: references, status, meters, then serial/money/interval.
        ("assets", {**asset, "category_code": "", "depot_code": ""}, "missing_field"),
        (
            "assets",
            {**asset, "category_code": "GHOST", "depot_code": "GHOST", "status": "floating"},
            "unknown_category",
        ),
        ("assets", {**asset, "depot_code": "GHOST", "status": "floating"}, "unknown_depot"),
        ("assets", {**asset, "status": "floating", "meter_hours": -1}, "bad_choice"),
        ("assets", {**asset, "meter_hours": -1, "last_service_meter": -1}, "bad_int"),
        ("assets", {**asset, "meter_hours": 1, "last_service_meter": 2, "serial": 7}, "bad_meter"),
        ("assets", {**asset, "serial": 7, "daily_rate_cents": -1}, "bad_text"),
        ("assets", {**asset, "daily_rate_cents": -1, "deposit_cents": -1}, "bad_money"),
        ("assets", {**asset, "deposit_cents": -1, "replacement_cents": -1}, "bad_money"),
        ("assets", {**asset, "replacement_cents": -1, "service_interval_hours": 0}, "bad_money"),
        ("assets", {**asset, "service_interval_hours": 0}, "bad_int"),
        ("assets", {k: v for k, v in asset.items() if k != "code"}, "missing_field"),
    ]
    for table, record, code in cases:
        before = snapshot(store)
        result = import_records(store, "importer", table, [record])
        assert result["imported"] == 0, (table, record)
        assert errors_of(result) == [(1, code)], (table, record)
        assert snapshot(store) == before
    # Whole-call order: actor, table, records shape, row cap; and a
    # whole-call refusal writes nothing at all.
    before = snapshot(store)
    whole: list[tuple[tuple[Any, ...], str]] = [
        ((" ", "charges", "junk"), "blank"),
        (("importer", "charges", "junk"), "not_importable"),
        (("importer", "customers", "junk"), "bad_import"),
        (("importer", "customers", ({"code": "X"},)), "bad_import"),
        (("importer", "customers", [{}] * (MAX_IMPORT_ROWS + 1)), "too_many_rows"),
    ]
    for args, code in whole:
        with raises_code(ValidationError, code):
            import_records(store, *args)
        assert snapshot(store) == before
    # A non-object row is a row error between good rows, not a refusal.
    # Good customer rows state credit_limit_cents: missing credit_limit
    # is refused by row (README), 0 means no credit limit.
    mixed = [
        {"code": "ONE", "name": "One", "credit_limit_cents": 0},
        "junk",
        7,
        None,
        {"code": "TWO", "name": "Two", "credit_limit_cents": 0},
    ]
    result = import_records(store, "importer", "customers", mixed)
    assert result["imported"] == 2
    assert errors_of(result) == [(2, "bad_row"), (3, "bad_row"), (4, "bad_row")]


def test_csv_parse_law(store: Store) -> None:
    text = (
        " code , name , credit_limit_cents , meter_hours , id , active \n"
        "\n"
        'ACME,"Acme, ""Builders""",007,42,9,true\n'
        ",,,,,\n"
        "BETA,  Beta  ,+5,5.0, 10 ,0\n"
        "GAMMA,Gamma,-0,-7,-3,yes\n"
        'DELTA,"line1\nline2",123456789012345678,1234567890123456789,1,1\n'
        "EPSILON,Epsilon,1234567890123456789,1,1,1\n"
        "SHORT,Only name\n"
    )
    assert parse_import_text(text, "csv") == rows(
        "code name credit_limit_cents meter_hours id active",
        ("ACME", 'Acme, "Builders"', 7, 42, "9", "true"),
        # A separators-only row is kept as an all-blank record so the
        # import can name it by row number (README), not skipped here.
        ("", "", "", "", "", ""),
        ("BETA", "Beta", "+5", "5.0", "10", "0"),
        ("GAMMA", "Gamma", 0, -7, "-3", "yes"),
        ("DELTA", "line1\nline2", 123456789012345678, "1234567890123456789", "1", "1"),
        ("EPSILON", "Epsilon", "1234567890123456789", 1, "1", "1"),
        ("SHORT", "Only name", "", "", "", ""),
    )
    # Exactly one formula-escape apostrophe is removed, and only when
    # the remainder is formula-like; ordinary apostrophes survive.
    cells = ["'=x", "''=x", "'ordinary", "''ordinary", "'\t=x", "'  -x", "=x", "'"]
    body = "".join(f"C{index},{cell}\n" for index, cell in enumerate(cells))
    parsed = parse_import_text("code,name\n" + body, "csv")
    names = ["=x", "'=x", "'ordinary", "''ordinary", "\t=x", "  -x", "=x", "'"]
    assert [row["name"] for row in parsed] == names
    assert parse_import_text("code,name\n", "csv") == []
    for bad in ("code, code\nA,B\n", "code,\nA,B\n", "code,name\nA,B,C\n", "", "   \n  "):
        with raises_code(ValidationError, "bad_import"):
            parse_import_text(bad, "csv")
    # Blank lines are skipped, but a separators-only row is named as
    # an empty row by its record number (README), never skipped
    # silently: it is record 2 here, and TWO's bad money is record 3.
    text = "code,name,credit_limit_cents\nONE,One,100\n\n,,\nTWO,Two,-5\nTHREE,Three,100\n"
    result = import_records(store, "importer", "customers", parse_import_text(text, "csv"))
    assert result["imported"] == 2
    assert errors_of(result) == [(2, "empty_row"), (3, "bad_money")]


def test_json_parse_law() -> None:
    expected = rows(
        "code credit_limit_cents blocked contact score tags", ("ACME", 100, True, None, 1.5, ["a"])
    )
    expected.append({"code": "BETA"})
    assert parse_import_text(json.dumps(expected), "json") == expected
    assert parse_import_text("[]", "json") == []
    bad_texts = ['{"code": "X"}', "[1]", '[{"code": "X"}, null]', "not json"]
    bad_texts += ['[{"code": "X", "code": "Y"}]', '[{"a": {"b": 1, "b": 2}}]']
    bad_texts += ['[{"x": NaN}]', '[{"x": Infinity}]', '[{"x": -Infinity}]', ""]
    bad_texts += ['[{"x": ' + "9" * 5000 + "}]", "[" * 5000 + "]" * 5000]
    for bad in bad_texts:
        with raises_code(ValidationError, "bad_import"):
            parse_import_text(bad, "json")
    # Format names are exact; the empty-text refusal is judged first.
    for fmt in ("JSON", "Csv", "yaml", "", None, 7):
        with raises_code(ValidationError, "bad_import_format"):
            parse_import_text("[]", fmt)  # type: ignore[arg-type]
    with raises_code(ValidationError, "bad_import"):
        parse_import_text("", "yaml")
    with raises_code(ValidationError, "bad_import"):
        parse_import_text(None, "json")  # type: ignore[arg-type]


def test_boundaries_and_defaults(store: Store) -> None:
    insert_depot(store, "NORTH")
    insert_category(store, "TOOLS")
    # Defaults: only code and name are required for depots/categories.
    # Customers also require credit_limit (README: blank, null, or
    # missing is refused by row, never guessed; write 0 for no limit),
    # so a code+name customer row is refused, and stating 0 imports
    # with the remaining defaults.
    for table, code in (("depots", "EAST"), ("categories", "POWER")):
        result = import_records(store, "importer", table, [{"code": code, "name": code}])
        assert result == {"imported": 1, "errors": []}
    refused = import_records(store, "importer", "customers", [{"code": "ACME", "name": "ACME"}])
    assert refused["imported"] == 0
    assert errors_of(refused) == [(1, "missing_field")]
    result = import_records(
        store, "importer", "customers", [{"code": "ACME", "name": "ACME", "credit_limit_cents": 0}]
    )
    assert result == {"imported": 1, "errors": []}
    depot = export_records(store, "depots")[-1]
    customer = export_records(store, "customers")[0]
    assert (depot["address"], depot["active"]) == ("", 1)
    assert (customer["contact"], customer["credit_limit_cents"], customer["blocked"]) == ("", 0, 0)
    for row in (depot, customer, export_records(store, "categories")[-1]):
        assert row["created_at"].endswith("Z") and "T" in row["created_at"]
    # Length and magnitude boundaries, each side of the line.
    asset = rows(
        "name category_code depot_code daily_rate_cents deposit_cents replacement_cents",
        ("Gen", "TOOLS", "NORTH", 0, 0, 0),
    )[0]
    big = rows(
        "code name contact credit_limit_cents id",
        ("C" * 64, "x" * 200, "y" * 500, MAX_AMOUNT_CENTS, 2**63 - 1),
    )[0]
    cases: list[tuple[str, dict[str, Any], str | None]] = [
        ("customers", big, None),
        ("customers", {"code": "C" * 65, "name": "Long"}, "too_long"),
        ("customers", {"code": "LONGNAME", "name": "x" * 201}, "too_long"),
        ("customers", {"code": "LONGCONTACT", "name": "Ok", "contact": "y" * 501}, "too_long"),
        (
            "customers",
            {"code": "RICH", "name": "Rich", "credit_limit_cents": MAX_AMOUNT_CENTS + 1},
            "bad_money",
        ),
        ("customers", {"code": "BIGID", "name": "Big", "id": 2**63}, "bad_int"),
        # Stated credit_limit 0 (README: missing is refused), so the
        # 18-digit text id boundary is what this row actually judges.
        (
            "customers",
            {"code": "TEXTID", "name": "Text", "id": "9" * 18, "credit_limit_cents": 0},
            None,
        ),
        ("customers", {"code": "TEXTID2", "name": "Text", "id": "9" * 19}, "bad_int"),
        ("depots", {"code": "WEST", "name": "West", "address": "z" * 500}, None),
        ("depots", {"code": "WEST2", "name": "West", "address": "z" * 501}, "too_long"),
        (
            "assets",
            {
                **asset,
                "code": "GEN-1",
                "serial": "s" * 120,
                "meter_hours": 2**63 - 1,
                "service_interval_hours": 2**63 - 1,
                "last_service_meter": 2**63 - 1,
            },
            None,
        ),
        ("assets", {**asset, "code": "GEN-2", "serial": "s" * 121}, "too_long"),
        ("assets", {**asset, "code": "GEN-3", "meter_hours": 2**63}, "bad_int"),
    ]
    for table, record, code in cases:
        result = import_records(store, "importer", table, [record])
        if code is None:
            assert result == {"imported": 1, "errors": []}, record
        else:
            assert errors_of(result) == [(1, code)], record
    # The actor boundary is a whole-call refusal, not a row error.
    extra = [{"code": "EXTRA", "name": "Extra"}]
    assert import_records(store, "a" * 120, "categories", extra)["imported"] == 1
    with raises_code(ValidationError, "too_long"):
        import_records(store, "a" * 121, "categories", [])
