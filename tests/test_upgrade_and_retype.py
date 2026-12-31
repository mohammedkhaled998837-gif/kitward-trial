"""Final checks on b67c473f, in the repo's style.

Hand numbers: rent 2 days at 50.00 = 100.00, tax 10% = 10.00, due 110.00.
"""

import sqlite3

import pytest

from conftest import Capsys, cli_ok, hire_cli, run_cli_json, seed_cli
from kitward.store import Store


@pytest.fixture
def k(tmp_path, capsys: Capsys):
    db = str(tmp_path / "k.db")
    seed_cli(
        db,
        capsys,
        category=("TOOLS", "Tools"),
        assets=(("DRILL-1", "Drill", "50.00", "0.00", "900.00"),),
        customer=("C1", "One"),
    )

    def call(*args, raw=False):
        if raw:
            return run_cli_json(db, capsys, *args)
        return cli_ok(db, capsys, *args)

    call.db = tmp_path / "k.db"
    call.dir = tmp_path
    call.capsys = capsys
    return call


def setup(k, tax=10):
    with Store.open(k.db) as store, store.transaction():
        store.connection.execute(
            "INSERT INTO shop_settings(id,name,timezone,currency,tax_percent,"
            "terms_days,updated_at) VALUES (1,'Shop','UTC','EGP',?,14,"
            "'2026-11-01T00:00:00Z')",
            (tax,),
        )


def hire(k, dep="0"):
    hire_cli(
        str(k.db),
        k.capsys,
        "C1",
        "2026-11-10T09:00:00Z",
        "2026-11-12T09:00:00Z",
        "DRILL-1",
        deposit=dep,
    )


def pay(k, *extra, amount="20.00", method="cash", rental=False, raw=False):
    args = ["rental", "pay", "--customer", "C1"]
    if rental:
        args += ["--rental", "1"]
    args += ["--amount", amount, "--method", method, *extra]
    return k(*args, raw=raw)


def bal(k):
    return k("customer", "balance", "C1")


def test_old_shop_upgrade(k):
    """Hired under the previous version, which kept no rate at checkout."""
    setup(k)
    hire(k)
    conn = sqlite3.connect(k.db)
    for table in ("rental_tax", "rental_terms", "rental_identity", "rental_invoice_issued"):
        if table == "rental_tax":
            conn.execute("DELETE FROM rental_tax")
        else:
            conn.execute("DROP TABLE " + table)
    tabs = [
        (row[0], row[1])
        for row in conn.execute("select name,sql from sqlite_master where sql like '%version%'")
    ]
    conn.execute(f"DELETE FROM {tabs[0][0]} WHERE version>23")  # noqa: S608
    conn.commit()
    conn.close()
    result = bal(k)
    assert result["balance_cents"] == 11000


def test_payment_retyped_with_the_hire(k):
    hire(k)
    pay(k, "--at", "2026-11-12T10:00:00Z")
    pay(
        k,
        "--kind",
        "refund",
        "--at",
        "2026-12-10T10:00:00Z",
        "--note",
        "payment correction",
    )
    code, _ = pay(k, "--at", "2026-11-12T10:00:00Z", method="card", rental=True, raw=True)
    assert code != 0


def test_payment_retyped_without_the_hire(k):
    hire(k)
    pay(k, "--at", "2026-11-12T10:00:00Z", rental=True)
    pay(
        k,
        "--kind",
        "refund",
        "--at",
        "2026-12-10T10:00:00Z",
        "--note",
        "payment correction",
        rental=True,
    )
    code, _ = pay(k, "--at", "2026-11-12T10:00:00Z", method="card", raw=True)
    assert code != 0
    pay(k, "--at", "2026-11-12T10:00:00Z", "--separate", method="card")


def test_export_to_a_missing_folder(k):
    code, result = k("export", "customers", "--out", str(k.dir / "no" / "x.csv"), raw=True)
    assert code != 0 and "Traceback" not in str(result)


def test_live_database(k):
    code, _ = k("export", "customers", "--out", str(k.db), "--overwrite", raw=True)
    assert code != 0
    assert k("customer", "list")


def test_tax_everywhere(k):
    setup(k)
    hire(k)
    assert bal(k)["balance_cents"] == 11000
    k("rental", "return", "1", "--at", "2026-11-12T09:00:00Z")
    pay(k, amount="110.00", method="card", rental=True)
    assert bal(k)["balance_cents"] == 0
    code, _ = pay(k, "--kind", "refund", amount="10.00", method="card", rental=True, raw=True)
    assert code != 0
    with Store.open(k.db) as store, store.transaction():
        store.connection.execute("UPDATE shop_settings SET tax_percent=20")
    assert bal(k)["balance_cents"] == 0


def test_deposit_kept_covers_the_tax(k):
    setup(k)
    hire(k, "0")
    aging = k("report", "aging", "--as-of", "2026-12-20T00:00:00Z", raw=True)
    assert "11000" in str(aging)
