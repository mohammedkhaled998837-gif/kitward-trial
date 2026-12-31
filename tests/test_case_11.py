"""Case 11: a closed month's reported number never changes afterwards.

Hand numbers (cents): a December invoice of 16000 is cancelled and
recreated in January (-16000 then +16000), then discounted by 4100 in
February. December stays 16000, January nets 0, February is -4100, so
Q4 2025 and year 2025 read 16000 while Q1 2026 and year 2026 read
-4100. A 1900 payment that really happened on 20 January but is only
recorded after the February correction is accepted on its true date,
leaving 10000 owed (16000 - 4100 - 1900).
"""

from __future__ import annotations

from conftest import Capsys, cli_ok


def test_closed_month_never_changes(db: str, capsys: Capsys) -> None:
    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok("init")
    ok("depot", "add", "--code", "MAIN", "--name", "Main")
    ok("category", "add", "--code", "TOOLS", "--name", "Tools")
    ok(
        "asset",
        "add",
        "--code",
        "A1",
        "--name",
        "A1",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "80.00",
        "--deposit",
        "0",
        "--replacement",
        "1000.00",
    )
    ok("customer", "add", "--code", "CUST-1", "--name", "Case Eleven")
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2025-12-10T09:00:00Z",
        "--to",
        "2025-12-12T09:00:00Z",
        "--asset",
        "A1",
    )
    ok("reservation", "confirm", "1")
    ok("rental", "checkout", "1", "--at", "2025-12-10T09:00:00Z", "--deposit-held", "0")
    ok("rental", "return", "1", "--at", "2025-12-12T09:00:00Z")

    def statement(start: str, end: str) -> dict:
        return ok("report", "statement", "CUST-1", "--from", start, "--to", end)

    def revenue_months(start: str, end: str) -> list[int]:
        # The closed month is read from the revenue trend, customer
        # scope: December's 16000 never moves whatever January and
        # February record afterwards.
        report = ok(
            "report",
            "trend",
            "--metric",
            "revenue",
            "--scope",
            "customer",
            "--from",
            start,
            "--to",
            end,
            "--customer",
            "CUST-1",
        )
        return [month["net_cents"] for month in report["customers"][0]["months"]]

    def revenue_total(start: str, end: str) -> int:
        report = ok(
            "report",
            "trend",
            "--metric",
            "revenue",
            "--scope",
            "customer",
            "--from",
            start,
            "--to",
            end,
            "--customer",
            "CUST-1",
        )
        return report["totals"]["net_cents"]

    december = statement("2025-12-01T00:00:00Z", "2026-01-01T00:00:00Z")
    assert [line["amount_cents"] for line in december["lines"]] == [16000]
    assert december["closing_balance_cents"] == 16000

    # January: the December invoice is cancelled and recreated.
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-160.00",
        "--at",
        "2026-01-05T09:00:00Z",
        "--note",
        "invoice cancelled",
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
        "160.00",
        "--at",
        "2026-01-05T10:00:00Z",
        "--note",
        "invoice recreated",
    )
    december = statement("2025-12-01T00:00:00Z", "2026-01-01T00:00:00Z")
    assert [line["amount_cents"] for line in december["lines"]] == [16000]
    assert december["closing_balance_cents"] == 16000
    january = statement("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert january["opening_balance_cents"] == 16000
    assert [line["amount_cents"] for line in january["lines"]] == [-16000, 16000]
    assert january["closing_balance_cents"] == 16000

    # February: a 41.00 discount on the January invoice.
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "no",
        "--amount",
        "-41.00",
        "--at",
        "2026-02-05T09:00:00Z",
        "--note",
        "discount",
    )
    january = statement("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert [line["amount_cents"] for line in january["lines"]] == [-16000, 16000]
    assert january["closing_balance_cents"] == 16000
    february = statement("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    assert february["opening_balance_cents"] == 16000
    assert [line["amount_cents"] for line in february["lines"]] == [-4100]
    assert february["closing_balance_cents"] == 11900

    # Quarterly, annual and year-end readings of the same movements.
    assert revenue_months("2025-12-01T00:00:00Z", "2026-03-01T00:00:00Z") == [
        16000,
        0,
        -4100,
    ]
    assert revenue_total("2025-10-01T00:00:00Z", "2026-01-01T00:00:00Z") == 16000
    assert revenue_total("2026-01-01T00:00:00Z", "2026-04-01T00:00:00Z") == -4100
    assert revenue_total("2025-01-01T00:00:00Z", "2026-01-01T00:00:00Z") == 16000
    assert revenue_total("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z") == -4100
    december = statement("2025-12-01T00:00:00Z", "2026-01-01T00:00:00Z")
    assert december["closing_balance_cents"] == 16000
    for scope in ("asset", "category", "depot", "kit"):
        report = ok(
            "report",
            "trend",
            "--metric",
            "revenue",
            "--scope",
            scope,
            "--from",
            "2025-12-01T00:00:00Z",
            "--to",
            "2026-03-01T00:00:00Z",
        )
        # The asset scope names its fleet net net_revenue_cents; the
        # kit scope's fleet net is the unkitted hire, no kit exists.
        key = "net_revenue_cents" if scope == "asset" else "net_cents"
        assert [month[key] for month in report["fleet_months"]] == [
            16000,
            0,
            -4100,
        ], scope

    # A payment that really happened in January, recorded after the
    # February correction, is accepted on its true January date.
    ok(
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "19.00",
        "--rental",
        "1",
        "--at",
        "2026-01-20T09:00:00Z",
    )
    january = statement("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")
    assert [line["balance_effect_cents"] for line in january["lines"]] == [
        -16000,
        16000,
        -1900,
    ]
    assert january["closing_balance_cents"] == 14100
    february = statement("2026-02-01T00:00:00Z", "2026-03-01T00:00:00Z")
    assert february["opening_balance_cents"] == 14100
    assert february["closing_balance_cents"] == 10000
    december = statement("2025-12-01T00:00:00Z", "2026-01-01T00:00:00Z")
    assert december["closing_balance_cents"] == 16000
