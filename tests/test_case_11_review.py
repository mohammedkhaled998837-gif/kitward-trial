"""Case 11 review, independent numbers: tax and custody follow the month.

Hand numbers (cents): December invoice subtotal 16000, tax at the
caller's 10 percent is 1600, total 17600, deposit held 7000. January
cancels and recreates it (subtotal 0, total 0) and refunds the 7000
deposit. February discounts 4100, so its tax credit is -410 and its
total -4510; December through February sums to 13090, which is
(16000 - 4100) at 10 percent. December never moves. The corrections
are entered taxed, as the December rent was, so each carries its
tax into its own month: subtotal from the revenue trend (customer
scope), tax from report tax, custody from report statement.
"""

from __future__ import annotations

from conftest import Capsys, cli_ok


def test_tax_and_custody_follow_correction_month(db: str, capsys: Capsys) -> None:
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
        "70.00",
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
    ok("rental", "checkout", "1", "--at", "2025-12-10T09:00:00Z", "--deposit-held", "70.00")
    ok("rental", "return", "1", "--at", "2025-12-12T09:00:00Z")

    def months(start: str, end: str) -> list[dict]:
        # One row per month, each figure from its ordinary report:
        # subtotal from the revenue trend, tax from report tax,
        # custody movement from the customer statement.
        trend = ok(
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
        rows = []
        previous_tax = 0
        previous_total = 0
        for month in trend["customers"][0]["months"]:
            year, number = (int(part) for part in month["month"].split("-"))
            first = f"{year:04d}-{number:02d}-01T00:00:00Z"
            following = f"{year + number // 12:04d}-{number % 12 + 1:02d}-01T00:00:00Z"
            # Tax is read cumulatively from the window start: an
            # isolated February floors its base at 0 and would lose
            # the -410 credit, while the cumulative position moves
            # 1600 -> 1600 -> 1190, so February's credit is -410.
            tax = ok(
                "report",
                "tax",
                "--from",
                start,
                "--to",
                following,
                "--tax-percent",
                "10",
            )
            statement = ok("report", "statement", "CUST-1", "--from", first, "--to", following)
            rows.append(
                {
                    "subtotal_cents": month["net_cents"],
                    "tax_cents": tax["tax_cents"] - previous_tax,
                    "total_cents": tax["total_with_tax_cents"] - previous_total,
                    "deposit_held_cents": sum(
                        line["amount_cents"]
                        for line in statement["lines"]
                        if line["kind"] == "deposit_held"
                    ),
                    "deposit_refunded_cents": -sum(
                        line["amount_cents"]
                        for line in statement["lines"]
                        if line["kind"] == "deposit_refund"
                    ),
                    "deposit_remaining_cents": (
                        statement["closing_custody_held_cents"]
                        - statement["opening_custody_held_cents"]
                    ),
                    "rental_count": month["rental_count"],
                }
            )
            previous_tax = tax["tax_cents"]
            previous_total = tax["total_with_tax_cents"]
        return rows

    december = months("2025-12-01T00:00:00Z", "2026-01-01T00:00:00Z")[0]
    assert december["subtotal_cents"] == 16000
    assert december["tax_cents"] == 1600
    assert december["total_cents"] == 17600
    assert december["deposit_held_cents"] == 7000
    assert december["deposit_remaining_cents"] == 7000
    assert december["rental_count"] == 1

    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "yes",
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
        "yes",
        "--amount",
        "160.00",
        "--at",
        "2026-01-05T10:00:00Z",
        "--note",
        "invoice recreated",
    )
    ok("rental", "refund-deposit", "1", "--amount", "70.00")
    # refund-deposit takes no --at; date its payment row in January,
    # when the refund really happened, to read the report months.
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute(
            "UPDATE payments SET created_at = '2026-01-06T09:00:00Z' WHERE kind = 'refund'"
        )
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--taxed",
        "yes",
        "--amount",
        "-41.00",
        "--at",
        "2026-02-05T09:00:00Z",
        "--note",
        "discount",
    )

    rows = months("2025-12-01T00:00:00Z", "2026-03-01T00:00:00Z")
    assert [row["total_cents"] for row in rows] == [17600, 0, -4510]
    assert [row["tax_cents"] for row in rows] == [1600, 0, -410]
    assert sum(row["total_cents"] for row in rows) == 13090
    # Custody is a flow per month: held rides in December, the refund
    # in January, so remaining moves +7000 then -7000 and sums to the
    # 0 still held.
    assert [row["deposit_held_cents"] for row in rows] == [7000, 0, 0]
    assert [row["deposit_refunded_cents"] for row in rows] == [0, 7000, 0]
    assert [row["deposit_remaining_cents"] for row in rows] == [7000, -7000, 0]
    assert sum(row["deposit_remaining_cents"] for row in rows) == 0

    # A January-only window still sees the correction, not December.
    january = months("2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z")[0]
    assert january["subtotal_cents"] == 0
    assert january["deposit_refunded_cents"] == 7000
