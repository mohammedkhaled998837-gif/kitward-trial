"""Property customer profitability: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E501, E701, E702 -- packed size cap
# fmt: off
import random; import re; from datetime import datetime, timedelta, timezone
from fractions import Fraction; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_customer, raises_code,
    run_cli_json, seed_cli)
from kitward import customer_profitability as cp
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc
def D(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ")
def rc(fr):
    mag = abs(fr); return (-1 if fr < 0 else 1) * ((2 * mag.numerator + mag.denominator) // (2 * mag.denominator))
def pct(part, total): return None if total <= 0 else rc(Fraction(part * 10000, total)) / 100
CUSTOMERS = [("ALPHA-1", 0), ("BRAVO-1", 1), ("CHARLIE-1", 0), ("DELTA-1", 0),
    ("echo-1", 0), ("FOXTROT-1", 0)]
# customer index, charges (kind, cents, at); one rental per entry
RENTALS = [(0, [("rental", 100001, D(1, 15)), ("late", 5000, D(2, 1)), ("damage", 30000, D(2, 10)),
        ("damage", -5000, D(2, 11)), ("delivery", 8000, D(2, 2)), ("delivery", -8000, D(2, 3)),
        ("cleaning", 4000, D(2, 4)), ("other", -1000, D(2, 5)), ("rental", 0, D(2, 6))]),
    (0, [("rental", 999999, D(3, 1)), ("other", 1, D(3, 1, 0))]),
    (1, [("rental", 50000, D(1, 20)), ("damage", -60000, D(1, 21)), ("other", 12345, D(2, 15))]),
    (3, [("rental", -20000, D(1, 10)), ("cleaning", -500, D(1, 12))]),
    (4, [("rental", 40000, D(2, 1))]),
    (5, [("rental", 30000, D(2, 1)), ("damage", 10000, D(2, 2))]),
    (1, [("delivery", -2500, D(3, 5)), ("late", 2500, D(3, 5))])]
def pricing(code, base, uplift, discount, quoted):
    return (f"customer {code}, 2 asset(s), 2026-02-01T09:00:00Z to 2026-02-03T09:00:00Z; "
        f"pricing base {base} cents, weekend uplift {uplift} cents, discount {discount} "
        f"cents, quoted {quoted} cents")
def code_detail(code, quoted, discount, total):
    return f"code SAVE10 customer {code} quoted_cents {quoted} discount_cents {discount} total_cents {total}"
# action, entity kind, entity ref (customer/rental index or ghost id), detail, at
AUDITS = [("reservation.created", "reservation", 0, pricing("ALPHA-1", 110000, 5000, 15000, 100000), D(1, 14)),
    ("reservation.created", "reservation", 2, pricing("BRAVO-1", 50000, 0, 0, 50000), D(1, 19)),
    ("reservation.created", "reservation", 0, pricing("BRAVO-1", 1000, 0, 100, 900), D(2, 1)),
    ("reservation.created", "reservation", 4, pricing("echo-1", 1000, 0, 100, 12345), D(2, 1)),
    ("reservation.created", "reservation", 5, "customer FOXTROT-1, 1 asset(s), plain booking", D(2, 1)),
    ("reservation.created", "customer", 3, pricing("DELTA-1", 1000, 0, 100, 900), D(2, 2)),
    ("discount_code.applied", "customer", 0, code_detail("ALPHA-1", 20000, 2500, 17500), D(1, 16)),
    ("discount_code.applied", "customer", 2, code_detail("CHARLIE-1", 10000, 10000, 0), D(2, 3)),
    ("discount_code.applied", "customer", 3, "code SAVE10 customer DELTA-1 garbled", D(2, 4)),
    ("discount_code.applied", "customer", 1, code_detail("ALPHA-1", 5000, 500, 4500), D(2, 5)),
    ("discount_code.applied", "customer", 999, code_detail("GHOST-1", 5000, 500, 4500), D(2, 6)),
    ("discount_code.applied", "reservation", 6, code_detail("BRAVO-1", 5000, 500, 4500), D(3, 4)),
    ("reservation.confirmed", "reservation", 0, "customer ALPHA-1 confirmed", D(1, 15))]
KINDS = ("rental", "late", "damage", "cleaning", "delivery", "other")
def seed(store):
    ids = [insert_customer(store, code, blocked=blocked) for code, blocked in CUSTOMERS]
    reservations = []
    for cust, charges in RENTALS:
        cur = store.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
            "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
            (ids[cust], stamp(D(1, 1)), stamp(D(4, 1)), stamp(D(1, 1))))
        reservations.append(cur.lastrowid)
        cur = store.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
            "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
            (reservations[-1], stamp(D(1, 1)), stamp(D(4, 1)), stamp(D(4, 1)), stamp(D(1, 1))))
        for kind, amount, at in charges:
            store.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
                "VALUES (?, ?, ?, ?)", (cur.lastrowid, kind, amount, stamp(at)))
    for action, entity, ref, detail, at in AUDITS:
        entity_id = ids[ref] if entity == "customer" and ref < len(ids) else \
            reservations[ref] if entity == "reservation" else ref
        store.connection.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
            "created_at) VALUES ('tester', ?, ?, ?, ?, ?)", (action, entity, entity_id, detail, stamp(at)))
    store.connection.commit(); return ids
PRICE_RE = re.compile(r"^customer (\S+), \d+ asset\(s\), \S+ to \S+; pricing base (\d{1,15}) "
    r"cents, weekend uplift (\d{1,15}) cents, discount (\d{1,15}) cents, quoted (\d{1,15}) cents$")
CODE_RE = re.compile(r"^code \S+ customer (\S+) quoted_cents (\d{1,15}) discount_cents (\d{1,15}) "
    r"total_cents (\d{1,15})$")
def model(start, end, customer_code=None, limit=None):
    rows = []
    for index, (code, blocked) in enumerate(CUSTOMERS):
        charges = [(kind, amount) for cust, items in RENTALS if cust == index
            for kind, amount, at in items if start <= at < end]
        rentals = {i for i, (cust, items) in enumerate(RENTALS) if cust == index
            and any(start <= at < end for _, _, at in items)}
        row: dict[str, Any] = {"customer_code": code, "name": f"Customer {code}",
            "blocked": bool(blocked), "rental_count": len(rentals), "charge_count": len(charges)}
        for kind in KINDS:
            row[f"{kind}_cents"] = sum(a for k, a in charges if k == kind)
        for kind in ("damage", "delivery"):
            row[f"{kind}_gross_cents"] = sum(a for k, a in charges if k == kind and a > 0)
            row[f"{kind}_credits_cents"] = sum(-a for k, a in charges if k == kind and a < 0)
        # module orders damage/delivery gross/credits before gross/net; dict equality ignores order
        row["gross_revenue_cents"] = sum(a for _, a in charges if a > 0)
        row["credits_cents"] = sum(-a for _, a in charges if a < 0)
        row["net_cents"] = sum(a for _, a in charges)
        row.update(pricing_discount_cents=0, discount_code_cents=0, discount_count=0,
            unreadable_discount_records=0)
        rows.append(row)
    unreadable = 0
    for action, entity, ref, detail, at in AUDITS:
        if not start <= at < end or action not in ("discount_code.applied", "reservation.created"):
            continue
        owner = ref if entity == "customer" and ref < len(CUSTOMERS) else \
            RENTALS[ref][0] if entity == "reservation" else None
        if action == "discount_code.applied":
            match = CODE_RE.match(detail)
            valid = entity == "customer" and owner is not None and match is not None \
                and match.group(1) == CUSTOMERS[owner][0] \
                and int(match.group(2)) - int(match.group(3)) == int(match.group(4))
            if not valid:
                unreadable += 1
                if owner is not None: rows[owner]["unreadable_discount_records"] += 1
                continue
            rows[owner]["discount_code_cents"] += int(match.group(3))  # type: ignore[union-attr]
            rows[owner]["discount_count"] += 1; continue
        if "; pricing " not in detail: continue
        match = PRICE_RE.match(detail)
        valid = entity == "reservation" and owner is not None and match is not None \
            and match.group(1) == CUSTOMERS[owner][0] \
            and int(match.group(2)) + int(match.group(3)) - int(match.group(4)) == int(match.group(5))
        if not valid:
            unreadable += 1
            if entity == "reservation" and owner is not None:
                rows[owner]["unreadable_discount_records"] += 1
            continue
        rows[owner]["pricing_discount_cents"] += int(match.group(4))  # type: ignore[union-attr]
        rows[owner]["discount_count"] += 1
    total_net = sum(r["net_cents"] for r in rows)
    for row in rows:
        recorded = row["pricing_discount_cents"] + row["discount_code_cents"]
        row["recorded_discount_cents"] = recorded
        row["recorded_discount_rate_percent"] = pct(recorded, row["net_cents"] + recorded)
        row["net_share_percent"] = pct(row["net_cents"], total_net)
    ranked = sorted(rows, key=lambda r: (-r["net_cents"], -r["gross_revenue_cents"], r["customer_code"]))
    for position, row in enumerate(ranked, 1): row["rank"] = position
    keys = ("rental_count", "charge_count", "rental_cents", "late_cents", "cleaning_cents",
        "other_cents", "damage_gross_cents", "damage_credits_cents", "damage_cents",
        "delivery_gross_cents", "delivery_credits_cents", "delivery_cents", "gross_revenue_cents",
        "credits_cents", "net_cents", "pricing_discount_cents", "discount_code_cents",
        "recorded_discount_cents", "discount_count")
    totals = {"customer_count": len(rows),
        "active_customer_count": sum(1 for r in rows if r["charge_count"]),
        **{key: sum(r[key] for r in rows) for key in keys},
        "unreadable_discount_records": unreadable}
    selected = [r for r in ranked if customer_code is None or r["customer_code"] == customer_code]
    truncated = limit is not None and len(selected) > limit
    if truncated: selected = selected[:limit]
    return {"starts_at": stamp(start), "ends_at": stamp(end), "customers": selected,
        "customer_count": len(selected), "truncated": truncated, "totals": totals}
def test_seeded_sweep_exact_model(store: Store) -> None:
    seed(store); before = audit_count(store); rng = random.Random(20261227)
    counters = dict.fromkeys(("truncated", "filtered", "unreadable", "negative", "share_none",
        "rate_none", "quiet", "tie"), 0)
    cases = [(D(1, 1), D(4, 1), None, None), (D(1, 1), D(1, 13), None, None),
        (D(2, 1, 0), D(2, 2, 0), None, 2), (D(1, 15), D(3, 1, 0), "ALPHA-1", None),
        (D(3, 1, 0), D(3, 2, 0), None, 1)]
    for _ in range(160):
        start = D(1, 1, 0) + timedelta(days=rng.randrange(0, 80), hours=rng.choice((0, 9, 23)))
        end = start + timedelta(days=rng.randrange(1, 60), hours=rng.choice((0, 1, 9)))
        cases.append((start, end, rng.choice((None, None, "ALPHA-1", "CHARLIE-1", "echo-1")),
            rng.choice((None, 1, 2, 3, 6, 1000))))
    for start, end, customer, limit in cases:
        expected = model(start, end, customer, limit)
        got = cp.customer_profitability(store, start, end, customer_code=customer, limit=limit)
        assert got == expected, (start, end, customer, limit)
        assert cp.profitability_rows(got) == expected["customers"]
        totals = expected["totals"]
        counters["truncated"] += expected["truncated"]; counters["filtered"] += customer is not None
        counters["unreadable"] += totals["unreadable_discount_records"] > 0
        counters["negative"] += any(r["net_cents"] < 0 for r in expected["customers"])
        counters["share_none"] += any(r["net_share_percent"] is None for r in expected["customers"])
        counters["rate_none"] += any(r["recorded_discount_rate_percent"] is None
            for r in expected["customers"])
        counters["quiet"] += any(r["charge_count"] == 0 for r in expected["customers"])
        nets = [r["net_cents"] for r in model(start, end)["customers"]]
        counters["tie"] += len(nets) != len(set(nets))
    assert all(value >= 3 for value in counters.values()), counters
    assert audit_count(store) == before
def test_boundaries_validation_rows_single(store: Store) -> None:
    seed(store); start, end = D(1, 1, 0), D(4, 1, 0)
    assert cp.customer_profitability(store, "2026-01-01T02:00:00+02:00", "2026-04-01t00:00:00z") \
        == model(start, end)
    single = cp.customer_profitability(store, start, end, customer_code=" ALPHA-1 ", limit=1)
    assert single == model(start, end, "ALPHA-1", 1) and single["customers"][0]["rank"] == 1
    assert cp.customer_profitability(store, start, end, limit=1000) == model(start, end, None, 1000)
    for foreign in ({}, {"customers": "x"}, {"customers": [{"customer_code": "A"}]}, []):
        with raises_code(ValidationError, "bad_report"): cp.profitability_rows(foreign)  # type: ignore[arg-type]
    for args, kwargs, code in ((("junk", "junk"), {"limit": 0}, "bad_time"),
            ((start, "junk"), {"limit": 0}, "bad_time"), ((end, start), {"limit": 0}, "bad_window"),
            ((start, start), {}, "bad_window"), ((start, end), {"limit": 0, "customer_code": "NOPE"}, "bad_int"),
            ((start, end), {"customer_code": "not a code!"}, "bad_code")):
        with raises_code(ValidationError, code):
            cp.customer_profitability(store, *args, **kwargs)  # type: ignore[arg-type]
    for bad_limit in (0, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"):
            cp.customer_profitability(store, start, end, limit=bad_limit)  # type: ignore[arg-type]
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00", "2026-02-01", "", "x" * 5000,
            None, 7, datetime(2026, 2, 1, 9), datetime(2026, 2, 1, 9, tzinfo=OffsetlessTz()),
            datetime(2026, 2, 1, 9, tzinfo=BrokenTz()), datetime(2026, 2, 1, 9, tzinfo=WideTz())):
        for args in ((bad, end), (start, bad)):
            if bad is None: continue  # None bounds default to now; flagged, not pinned
            with raises_code(ValidationError, "bad_time") as caught:
                cp.customer_profitability(store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    with raises_code(NotFoundError, "customer_not_found"):
        cp.customer_profitability(store, start, end, customer_code="alpha-1")
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys)
    opened = Store.open(db)
    cust = opened.fetch_one("SELECT id FROM customers WHERE code = 'CUST-1'")
    assert cust is not None
    cur = opened.connection.execute("INSERT INTO reservations(customer_id, starts_at, ends_at, "
        "status, quoted_cents, deposit_cents, created_at) VALUES (?, ?, ?, 'fulfilled', 0, 0, ?)",
        (cust["id"], stamp(D(2, 1)), stamp(D(2, 3)), stamp(D(2, 1))))
    reservation = cur.lastrowid
    cur = opened.connection.execute("INSERT INTO rentals(reservation_id, checked_out_at, due_at, "
        "returned_at, status, deposit_held_cents, created_at) VALUES (?, ?, ?, ?, 'returned', 0, ?)",
        (reservation, stamp(D(2, 1)), stamp(D(2, 3)), stamp(D(2, 3)), stamp(D(2, 1))))
    for kind, amount in (("rental", 25000), ("damage", -5000)):
        opened.connection.execute("INSERT INTO charges(rental_id, kind, amount_cents, created_at) "
            "VALUES (?, ?, ?, ?)", (cur.lastrowid, kind, amount, stamp(D(2, 2))))
    opened.connection.execute("INSERT INTO audit_log(actor, action, entity, entity_id, detail, "
        "created_at) VALUES ('tester', 'discount_code.applied', 'customer', ?, ?, ?)",
        (cust["id"], code_detail("CUST-1", 25000, 2500, 22500), stamp(D(2, 1))))
    opened.connection.commit()
    expected = cp.customer_profitability(opened, D(2, 1, 0), D(3, 1, 0)); opened.close()
    code, document = run_cli_json(db, capsys, "report", "customer-profitability",
        "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z")
    assert code == 0 and document == expected
    code, rows = run_cli_json(db, capsys, "report", "customer-profitability-rows",
        "--from", "2026-02-01T02:00:00+02:00", "--to", "2026-03-01T00:00:00Z", "--limit", "1")
    assert code == 0 and rows == expected["customers"]
    code, document = run_cli_json(db, capsys, "report", "customer-profitability",
        "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z", "--customer", "NOPE")
    assert code == 1 and document["error"] == "customer_not_found"
    code, document = run_cli_json(db, capsys, "report", "customer-profitability",
        "--from", "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and document["error"] == "bad_window"
    code, document = run_cli_json(db, capsys, "report", "customer-profitability",
        "--from", "2026-02-01T00:00:00Z", "--to", "2026-03-01T00:00:00Z", "--limit", "0")
    assert code == 2 and document["error"] == "bad_int"
    with pytest.raises(SystemExit) as caught:
        run_cli_json(db, capsys, "report", "customer-profitability",
            "--from", "junk", "--to", "2026-03-01T00:00:00Z")
    assert caught.value.code == 2
