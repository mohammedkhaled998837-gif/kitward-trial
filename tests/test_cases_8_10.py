"""Cases 8-10: correction after month end, old-debt correction, overdue stays.

Hand numbers (cents): March charges 100000 + 50000 = 150000. April
corrections -20000 and -50000 close April at 80000; May opens at 80000.
A 100000 debt due 2026-03-12 is 30 days old on 2026-04-11; a +20000
increase recorded that day is current, the unchanged 100000 keeps its age.
An unreturned rental due 2026-03-12 stays overdue after retention purge.
"""

from __future__ import annotations

from conftest import Capsys, cli_ok, run_cli_json


def _seed(db: str, capsys: Capsys) -> None:
    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok("init")
    ok("depot", "add", "--code", "MAIN", "--name", "Main")
    ok("category", "add", "--code", "TOOLS", "--name", "Tools")
    for code in ("A1", "A2", "A3"):
        ok(
            "asset",
            "add",
            "--code",
            code,
            "--name",
            code,
            "--category",
            "TOOLS",
            "--depot",
            "MAIN",
            "--daily-rate",
            "500.00",
            "--deposit",
            "0",
            "--replacement",
            "1000.00",
        )
    ok("customer", "add", "--code", "CUST-1", "--name", "Case Eight")
    ok("customer", "add", "--code", "CUST-2", "--name", "Case Nine Ten")
    # Rental 1: 2026-03-10 -> 12, two days at 500.00 = 100000, returned.
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-03-10T09:00:00Z",
        "--to",
        "2026-03-12T09:00:00Z",
        "--asset",
        "A1",
    )
    ok("reservation", "confirm", "1")
    ok("rental", "checkout", "1", "--at", "2026-03-10T09:00:00Z", "--deposit-held", "0")
    ok("rental", "return", "1", "--at", "2026-03-12T09:00:00Z")
    # Rental 2: 2026-03-15 -> 16, one day = 50000, returned.
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-03-15T09:00:00Z",
        "--to",
        "2026-03-16T09:00:00Z",
        "--asset",
        "A2",
    )
    ok("reservation", "confirm", "2")
    ok("rental", "checkout", "2", "--at", "2026-03-15T09:00:00Z", "--deposit-held", "0")
    ok("rental", "return", "2", "--at", "2026-03-16T09:00:00Z")
    # Rental 3: due 2026-03-12, 100000, never returned.
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-2",
        "--from",
        "2026-03-10T09:00:00Z",
        "--to",
        "2026-03-12T09:00:00Z",
        "--asset",
        "A3",
    )
    ok("reservation", "confirm", "3")
    ok("rental", "checkout", "3", "--at", "2026-03-10T09:00:00Z", "--deposit-held", "0")


def test_correction_after_month_end_and_old_debt_age(db: str, capsys: Capsys) -> None:
    _seed(db, capsys)

    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    march = ok(
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-03-01T00:00:00Z",
        "--to",
        "2026-04-01T00:00:00Z",
    )
    assert march["opening_balance_cents"] == 0
    assert [line["amount_cents"] for line in march["lines"]] == [100000, 50000]
    assert march["closing_balance_cents"] == 150000

    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-200.00",
        "--at",
        "2026-04-05T09:00:00Z",
        "--note",
        "correction to 800",
    )
    ok(
        "rental",
        "charge",
        "2",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-500.00",
        "--at",
        "2026-04-06T09:00:00Z",
        "--note",
        "cancelled",
    )

    april = ok(
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-04-01T00:00:00Z",
        "--to",
        "2026-05-01T00:00:00Z",
    )
    assert april["opening_balance_cents"] == 150000
    assert [line["amount_cents"] for line in april["lines"]] == [-20000, -50000]
    assert april["closing_balance_cents"] == 80000
    may = ok(
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-05-01T00:00:00Z",
        "--to",
        "2026-06-01T00:00:00Z",
    )
    assert may["opening_balance_cents"] == 80000

    # Aging as of 2026-04-11 agrees with the April statement so far:
    # CUST-1 owes the corrected 80000, aged from the March due date.
    aging = ok("report", "aging", "--as-of", "2026-04-11T09:00:00Z")
    rows = {row["customer_code"]: row for row in aging["customers"]}
    assert rows["CUST-1"]["balance_cents"] == 80000
    assert rows["CUST-1"]["days_1_30_cents"] == 80000
    assert rows["CUST-2"]["balance_cents"] == 100000
    assert rows["CUST-2"]["days_1_30_cents"] == 100000
    assert rows["CUST-2"]["current_cents"] == 0

    # Case 9: increase the old debt by 20000 on 2026-04-11. The unchanged
    # 100000 keeps its 30 days; only the increase starts that day.
    ok(
        "rental",
        "charge",
        "3",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "200.00",
        "--at",
        "2026-04-11T09:00:00Z",
        "--note",
        "corrected number up",
    )
    aging = ok("report", "aging", "--as-of", "2026-04-11T09:00:00Z")
    rows = {row["customer_code"]: row for row in aging["customers"]}
    assert rows["CUST-2"]["balance_cents"] == 120000
    assert rows["CUST-2"]["days_1_30_cents"] == 100000
    assert rows["CUST-2"]["current_cents"] == 20000
    assert rows["CUST-2"]["oldest_due_at"] == "2026-03-12T09:00:00Z"

    # Case 10: overdue rental 3 stays on the morning list after cleanup.
    overdue = ok("report", "overdue", "--as-of", "2026-03-13T09:00:00Z")
    assert [row["rental_id"] for row in overdue] == [3]
    ok("retention", "purge-notifications", "--before", "2026-04-01T00:00:00Z")
    overdue = ok("report", "overdue", "--as-of", "2026-04-11T09:00:00Z")
    assert [(row["rental_id"], row["days_overdue"]) for row in overdue] == [(3, 30)]
    _code, doctor = run_cli_json(db, capsys, "doctor", "--at", "2026-04-11T09:00:00Z")
    check = {row["name"]: row for row in doctor["checks"]}["overdue_rentals"]
    assert check["count"] == 1 and check["sample_ids"] == [3]


def test_overcorrection_credit_agrees_with_statement(db: str, capsys: Capsys) -> None:
    """A correction larger than its rental is customer credit, not dropped.

    Hand numbers: March 100000 + 50000 = 150000. April corrections on
    rental 1 of -20000 and -90000 leave rental 1 at -10000 and rental 2
    at 50000, so the statement closes April at 40000 and aging at
    11 April must say 40000, not rental 2's untouched 50000. A
    correction dated before the charge it corrects counts the same:
    CUST-2's 100000 less a -10000 correction dated 5 March is 90000.
    """
    _seed(db, capsys)

    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-200.00",
        "--at",
        "2026-04-05T09:00:00Z",
        "--note",
        "correction to 800",
    )
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-900.00",
        "--at",
        "2026-04-06T09:00:00Z",
        "--note",
        "overcorrection",
    )
    ok(
        "rental",
        "charge",
        "3",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-100.00",
        "--at",
        "2026-03-05T09:00:00Z",
        "--note",
        "credit before checkout",
    )
    april = ok(
        "report",
        "statement",
        "CUST-1",
        "--from",
        "2026-04-01T00:00:00Z",
        "--to",
        "2026-05-01T00:00:00Z",
    )
    assert april["opening_balance_cents"] == 150000
    assert [line["amount_cents"] for line in april["lines"]] == [-20000, -90000]
    assert april["closing_balance_cents"] == 40000
    aging = ok("report", "aging", "--as-of", "2026-04-11T09:00:00Z")
    rows = {row["customer_code"]: row for row in aging["customers"]}
    assert rows["CUST-1"]["balance_cents"] == 40000
    assert rows["CUST-1"]["days_1_30_cents"] == 40000
    assert rows["CUST-2"]["balance_cents"] == 90000
    assert rows["CUST-2"]["days_1_30_cents"] == 90000
