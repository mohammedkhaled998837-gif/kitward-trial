"""Non-author review of the deposit-refund method refusal (9589ca20).

Hand figures, worked before running. Tax 0, today pinned by mock to
2026-12-30. The drill is 25.00 a day for 3 days (75.00) returned with
15.00 damage: charges 90.00, deposit held 100.00, due 90.00.

- Refunding 10.00 of the deposit by method "deposit" must refuse in
  every spelling a clerk can type or paste -- spaces, capitals, a
  zero-width space inside the word, fullwidth letters, a long s, a
  dotted capital I and a Cyrillic o --
  on the screen and from the CLI alike, writing zero rows each time:
  due stays 90.00 and the whole 100.00 stays in custody. A spelling
  that slips through hands custody back across no counter while the
  90.00 stays due, so the held money vanishes.
- Other methods still hand custody back: 25.00 by card on the screen,
  15.00 by bank transfer from the CLI and 10.00 by a zero-width
  spelling of "cash" (stored as the cash it reads as) leave 50.00 in
  custody and the due still 90.00.
- Paying 40.00 by a zero-width spelling of "deposit" is keeping
  custody against the balance, so it must count as applied: due
  50.00, applied 40.00, remaining custody 10.00. Paying 11.00 more
  by a fullwidth spelling from the CLI must refuse naming the 10.00
  still held; a spelling that dodges the cap invents 1.00.
- Correcting 15.00 of that payment by a fullwidth spelling releases
  it: due 65.00, applied 25.00, remaining 25.00. Correcting 26.00 by
  a zero-width spelling from the CLI must refuse, because only 25.00
  is applied. Refunding the last 25.00 in cash leaves custody out
  25.00 + 15.00 + 10.00 + 25.00 refunded plus 25.00 applied = the
  100.00 held, exactly once, and paying the 65.00 due in cash
  closes the invoice at 0.00.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from conftest import Capsys
from money_screen_helpers import (
    assert_invoice,
    book_reservation,
    cli_correct_refused,
    cli_pay_rental,
    cli_refund_deposit,
    correct_payment,
    hire_and_return,
    money_shop,
    pay,
    payments_of,
    refund,
)
from test_webui import assert_refused, rows

ZERO_WIDTH = "depo\u200bsit"
FULLWIDTH = "\uff44\uff45\uff50\uff4f\uff53\uff49\uff54"
LONG_S = "depo\u017fit"
DOTTED_I = "DEPOS\u0130T"
CYRILLIC_O = "dep\u043esit"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("kitward.store.shop_today", lambda store: date(2026, 12, 30))


def test_deposit_refund_method_spellings_and_correction(tmp_path: Path, capsys: Capsys) -> None:
    screen = money_shop(tmp_path)
    base = book_reservation(screen, "2026-12-20", "2026-12-23")
    hire_and_return(screen, base, "2026-12-20T09:00", "2026-12-23T09:00", "15.00")
    rental_id = str(rows(screen.db_path, "SELECT MAX(id) FROM rentals")[0][0])
    db = str(screen.db_path)
    assert_invoice(screen, base, "Balance due 90.00 EGP")

    for method in (
        " Deposit ",
        "DEPOSIT",
        "\tdeposit\n",
        ZERO_WIDTH,
        FULLWIDTH,
        LONG_S,
        DOTTED_I,
        CYRILLIC_O,
    ):
        refused = assert_refused(
            screen.post(f"{base}/refund-deposit", {"amount": "10.00", "method": method})
        )
        assert "deposit" in refused.text.lower()
        assert payments_of(screen) == [("deposit", "", 10000)]
    for method in ("DePoSiT", ZERO_WIDTH):
        code, document = cli_refund_deposit(db, capsys, rental_id, "10.00", method)
        assert code != 0, document
        assert document["error"] == "bad_choice"
        assert rows(screen.db_path, "SELECT COUNT(*) FROM payments") == [(1,)]
    assert_invoice(screen, base, "Balance due 90.00 EGP")

    refund(screen, base, "25.00", "card")
    code, document = cli_refund_deposit(db, capsys, rental_id, "15.00", "bank transfer")
    assert code == 0, document
    refund(screen, base, "10.00", "ca\u200bsh")
    home = screen.get().text
    assert "balance due including tax 90.00 EGP" in home
    assert "refunded 50.00 EGP" in home
    assert "remaining 50.00 EGP" in home

    pay(screen, base, "40.00", ZERO_WIDTH)
    home = screen.get().text
    assert "balance due including tax 50.00 EGP" in home
    assert "applied to balance 40.00 EGP, remaining 10.00 EGP" in home

    code, document = cli_pay_rental(db, capsys, "CUST-1", rental_id, "11.00", FULLWIDTH)
    assert code != 0, document
    assert document["error"] == "deposit_exceeded"
    assert "10.00" in document["message"]

    correct_payment(screen, base, "15.00", FULLWIDTH)
    home = screen.get().text
    assert "balance due including tax 65.00 EGP" in home
    assert "applied to balance 25.00 EGP, remaining 25.00 EGP" in home

    document = cli_correct_refused(db, capsys, rental_id, "26.00", ZERO_WIDTH)
    assert document["error"] == "refund_exceeds_applied_deposit"
    assert "25.00" in document["message"]

    refund(screen, base, "25.00")
    pay(screen, base, "65.00", "cash")
    # Sent invoice due 90.00; since issue paid in full.
    assert_invoice(screen, base, "Balance due 90.00 EGP", "balance due now 0.00 EGP")
    assert rows(
        screen.db_path,
        "SELECT method, amount_cents FROM payments "
        "WHERE kind = 'refund' AND note LIKE 'deposit refund%' ORDER BY id",
    ) == [("card", 2500), ("bank transfer", 1500), ("cash", 1000), ("cash", 2500)]
