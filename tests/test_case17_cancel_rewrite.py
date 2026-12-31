"""Case 17: cancel an entry and rewrite it backdated.

Hand numbers (cents): one rental day at 25.00 = 2500, plus a charge of
100.00 dated 2026-11-20, so the November statement closes at 12500.
On 2026-12-11 the charge is cancelled (-10000 dated that day) and the
operator tries to rewrite it dated 2026-11-20 with different wording,
dated 2026-11-20 under a different kind, and dated 2026-11-19. In no
variant may the November statement count both entries (it would close
at 22500); the rewrite is refused with the command that records the
replacement on the cancellation day instead, kind and note included.
Following that command leaves November at 12500 and December opening
12500, lines -10000 and +10000, closing 12500: the difference shows
only from 11 December. A genuine second purchase of 100.00 on
2026-11-20, with no cancellation, enters normally and November then
closes at 22500 because two purchases really happened.
"""

from __future__ import annotations

import pytest

from conftest import Capsys, cli_ok, run_cli_json

NOV = ("--from", "2026-11-01T00:00:00Z", "--to", "2026-12-01T00:00:00Z")
DEC = ("--from", "2026-12-01T00:00:00Z", "--to", "2027-01-01T00:00:00Z")


def _world(db: str, capsys: Capsys) -> object:
    def ok(*args: str) -> object:
        return cli_ok(db, capsys, *args)

    ok("init")
    ok("depot", "add", "--code", "MAIN", "--name", "Main depot")
    ok("category", "add", "--code", "TOOLS", "--name", "Tools")
    ok(
        "asset",
        "add",
        "--code",
        "DRILL-1",
        "--name",
        "Rotary drill",
        "--category",
        "TOOLS",
        "--depot",
        "MAIN",
        "--daily-rate",
        "25.00",
        "--deposit",
        "0",
        "--replacement",
        "450.00",
    )
    ok("customer", "add", "--code", "CUST-1", "--name", "Example Customer")
    ok(
        "reservation",
        "create",
        "--customer",
        "CUST-1",
        "--from",
        "2026-11-18T09:00:00Z",
        "--to",
        "2026-11-19T09:00:00Z",
        "--asset",
        "DRILL-1",
    )
    ok("reservation", "confirm", "1")
    ok("rental", "checkout", "1", "--at", "2026-11-18T09:00:00Z", "--deposit-held", "0")
    ok("rental", "return", "1", "--at", "2026-11-19T09:00:00Z")
    ok(
        "rental",
        "charge",
        "1",
        "--kind",
        "other",
        "--amount",
        "100.00",
        "--taxed",
        "no",
        "--at",
        "2026-11-20T09:00:00Z",
        "--note",
        "fuel",
    )
    return ok


def _charge(kind: str, amount: str, at: str, note: str) -> tuple[str, ...]:
    return (
        "rental",
        "charge",
        "1",
        "--kind",
        kind,
        "--amount",
        amount,
        "--taxed",
        "no",
        "--at",
        at,
        "--note",
        note,
    )


@pytest.mark.parametrize(
    ("kind", "at", "note"),
    [
        ("other", "2026-11-20T09:00:00Z", "diesel"),
        ("delivery", "2026-11-20T09:00:00Z", "fuel"),
        ("other", "2026-11-19T09:00:00Z", "fuel"),
    ],
)
def test_backdated_rewrite_after_cancellation_refused(
    db: str, capsys: Capsys, kind: str, at: str, note: str
) -> None:
    ok = _world(db, capsys)  # type: ignore[operator]

    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 12500

    ok(*_charge("other", "-100.00", "2026-12-11T09:00:00Z", "cancelled fuel"))

    code, document = run_cli_json(db, capsys, *_charge(kind, "100.00", at, note))
    assert code != 0
    assert document["error"] == "backdated_rewrite"
    message = document["message"]
    # The refusal names the command that actually fixes it, with the new
    # kind and wording, dated the cancellation day.
    assert f"rental charge 1 --kind {kind} --amount 100.00 --taxed no" in message
    assert "--at 2026-12-11T09:00:00Z" in message
    assert note in message

    # Nothing was written: November still counts the entry once.
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 12500

    ok(*_charge(kind, "100.00", "2026-12-11T09:00:00Z", note))
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 12500
    december = ok("report", "statement", "CUST-1", *DEC)
    assert december["opening_balance_cents"] == 12500
    assert [(line["kind"], line["amount_cents"]) for line in december["lines"]] == [
        ("other", -10000),
        (kind, 10000),
    ]
    assert december["closing_balance_cents"] == 12500


def test_genuine_second_purchase_same_day_enters(db: str, capsys: Capsys) -> None:
    ok = _world(db, capsys)  # type: ignore[operator]

    ok(*_charge("other", "100.00", "2026-11-20T10:00:00Z", "second purchase"))
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 22500


def test_charge_rewrite_after_original_day_before_cancellation_refused(
    db: str, capsys: Capsys
) -> None:
    """Hand: charge 10.00 dated 12 Nov, cancelled 4 Dec; rewriting it
    dated 20 Nov (after the original, before the cancellation) under
    another kind and taxed refuses, naming both complete commands.
    Only --separate records it, as a genuinely separate purchase."""
    ok = _world(db, capsys)  # type: ignore[operator]
    ok(*_charge("other", "10.00", "2026-11-12T09:00:00Z", "toll"))
    ok(*_charge("other", "-10.00", "2026-12-04T09:00:00Z", "cancelled toll"))

    rewrite = (
        "rental",
        "charge",
        "1",
        "--kind",
        "delivery",
        "--amount",
        "10.00",
        "--taxed",
        "yes",
        "--at",
        "2026-11-20T09:00:00Z",
        "--note",
        "road toll",
    )
    code, document = run_cli_json(db, capsys, *rewrite)
    assert code != 0
    assert document["error"] == "backdated_rewrite"
    message = document["message"]
    assert (
        "rental charge 1 --kind delivery --amount 10.00 --taxed yes "
        "--at 2026-12-04T09:00:00Z --note 'road toll'"
    ) in message
    assert (
        "rental charge 1 --kind delivery --amount 10.00 --taxed yes "
        "--at 2026-11-20T09:00:00Z --note 'road toll' --separate"
    ) in message

    # November: rent 2500 + fuel 10000 + toll 1000, counted once each.
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 13500

    ok(*rewrite, "--separate")
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 14500

    import sqlite3

    rows = (
        sqlite3.connect(db)
        .execute("SELECT detail FROM audit_log WHERE action = 'rental.charge' ORDER BY id")
        .fetchall()
    )
    assert rows[-1][0].endswith("separate")


def test_payment_rewrite_before_correction_refused(db: str, capsys: Capsys) -> None:
    """Hand: payment 20.00 dated 9 Dec, corrected by an equal refund
    10 Dec; rewriting it dated 9 Dec refuses with both commands, and
    only --separate records a genuinely separate payment."""
    ok = _world(db, capsys)  # type: ignore[operator]
    pay = (
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        "--amount",
        "20.00",
        "--rental",
        "1",
        "--method",
        "cash",
    )
    ok(*pay, "--at", "2026-12-09T09:00:00Z", "--note", "part payment")
    ok(
        *pay,
        "--kind",
        "refund",
        "--at",
        "2026-12-10T09:00:00Z",
        "--note",
        "payment correction",
    )

    code, document = run_cli_json(
        db, capsys, *pay, "--at", "2026-12-09T10:00:00Z", "--note", "part payment"
    )
    assert code != 0
    assert document["error"] == "backdated_rewrite"
    message = document["message"]
    assert (
        "rental pay --customer CUST-1 --amount 20.00 --kind payment "
        "--rental 1 --method cash --at 2026-12-10T09:00:00Z "
        "--note 'part payment'"
    ) in message
    assert (
        "rental pay --customer CUST-1 --amount 20.00 --kind payment "
        "--rental 1 --method cash --at 2026-12-09T10:00:00Z "
        "--note 'part payment' --separate"
    ) in message

    # December payments net to zero: 2000 paid, 2000 corrected back,
    # so December closes where November did, at 12500.
    december = ok("report", "statement", "CUST-1", *DEC)
    assert december["closing_balance_cents"] == 12500

    ok(*pay, "--at", "2026-12-09T10:00:00Z", "--note", "part payment", "--separate")
    december = ok("report", "statement", "CUST-1", *DEC)
    assert december["closing_balance_cents"] == 10500

    import sqlite3

    rows = (
        sqlite3.connect(db)
        .execute("SELECT detail FROM audit_log WHERE action = 'payment.record' ORDER BY id")
        .fetchall()
    )
    assert rows[-1][0].endswith("separate")


@pytest.mark.parametrize("original_names_rental", [False, True])
def test_payment_retyped_with_or_without_the_hire_refused(
    db: str, capsys: Capsys, original_names_rental: bool
) -> None:
    """Hand: payment 20.00 dated 12 Nov, corrected 10 Dec, then retyped
    dated 12 Nov naming the rental the original omitted, or omitting
    the rental the original named. It is the same money either way, so
    it refuses instead of counting twice; only --separate records a
    genuinely separate payment."""
    ok = _world(db, capsys)  # type: ignore[operator]
    rental = ("--rental", "1") if original_names_rental else ()
    pay = ("rental", "pay", "--customer", "CUST-1", *rental, "--amount", "20.00")
    ok(*pay, "--method", "cash", "--at", "2026-11-12T10:00:00Z")
    ok(
        *pay,
        "--method",
        "cash",
        "--kind",
        "refund",
        "--at",
        "2026-12-10T10:00:00Z",
        "--note",
        "payment correction",
    )

    rewrite_rental = () if original_names_rental else ("--rental", "1")
    rewrite = (
        "rental",
        "pay",
        "--customer",
        "CUST-1",
        *rewrite_rental,
        "--amount",
        "20.00",
        "--method",
        "card",
        "--at",
        "2026-11-12T10:00:00Z",
    )
    code, document = run_cli_json(db, capsys, *rewrite)
    assert code != 0
    assert document["error"] == "backdated_rewrite"

    # November still counts the payment once: 12500 owed, 2000 paid.
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 10500

    ok(*rewrite, "--separate")
    november = ok("report", "statement", "CUST-1", *NOV)
    assert november["closing_balance_cents"] == 8500


@pytest.mark.parametrize("separate", [False, True])
def test_refund_rewrite_before_cancellation_refused(
    db: str, capsys: Capsys, separate: bool
) -> None:
    """Hand: pay 300.00 on 1 Dec, refund 50.00 on 2 Dec and 20.00 on
    9 Dec, so December refunds total 70.00 and December closes at
    12500 - 30000 + 7000 = -10500. The 20.00 refund is cancelled on
    4 Jan by a payment noted "refund correction"; retyping it by card
    dated 9 Dec (naming the rental the original omitted) must refuse,
    or December refunds would read 90.00 and close at -8500. The
    replacement on the cancellation day, or --separate for a genuinely
    separate refund, records it."""
    ok = _world(db, capsys)  # type: ignore[operator]
    pay = ("rental", "pay", "--customer", "CUST-1")
    ok(*pay, "--amount", "300.00", "--method", "cash", "--at", "2026-12-01T09:00:00Z")
    ok(
        *pay,
        "--amount",
        "50.00",
        "--kind",
        "refund",
        "--method",
        "cash",
        "--at",
        "2026-12-02T09:00:00Z",
    )
    ok(
        *pay,
        "--amount",
        "20.00",
        "--kind",
        "refund",
        "--method",
        "cash",
        "--at",
        "2026-12-09T09:00:00Z",
        "--note",
        "overcharge back",
    )
    december = ok("report", "statement", "CUST-1", *DEC)
    assert december["closing_balance_cents"] == -10500
    ok(
        *pay,
        "--amount",
        "20.00",
        "--method",
        "cash",
        "--at",
        "2027-01-04T09:00:00Z",
        "--note",
        "refund correction",
    )

    rewrite = (
        *pay,
        "--amount",
        "20.00",
        "--kind",
        "refund",
        "--rental",
        "1",
        "--method",
        "card",
        "--at",
        "2026-12-09T09:00:00Z",
        "--note",
        "overcharge back",
    )
    code, document = run_cli_json(db, capsys, *rewrite)
    assert code != 0
    assert document["error"] == "backdated_rewrite"
    message = document["message"]
    assert (
        "rental pay --customer CUST-1 --amount 20.00 --kind refund "
        "--rental 1 --method card --at 2027-01-04T09:00:00Z "
        "--note 'overcharge back'"
    ) in message
    assert (
        "rental pay --customer CUST-1 --amount 20.00 --kind refund "
        "--rental 1 --method card --at 2026-12-09T09:00:00Z "
        "--note 'overcharge back' --separate"
    ) in message

    # Nothing was written: December refunds still total 70.00.
    december = ok("report", "statement", "CUST-1", *DEC)
    assert december["closing_balance_cents"] == -10500

    if separate:
        ok(*rewrite, "--separate")
        december = ok("report", "statement", "CUST-1", *DEC)
        assert december["closing_balance_cents"] == -8500
    else:
        ok(*rewrite[:-2], "--at", "2027-01-04T09:00:00Z", "--note", "overcharge back")
        december = ok("report", "statement", "CUST-1", *DEC)
        assert december["closing_balance_cents"] == -10500
