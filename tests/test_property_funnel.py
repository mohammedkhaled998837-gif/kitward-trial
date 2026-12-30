"""Property booking funnel: exact model sweep, boundaries, CLI law."""

# ruff: noqa: S311, I001, E701, E702, E704, SIM905, S608, B905, RUF005 -- packed size cap
# fmt: off
import random; from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal; from typing import Any; import pytest
from conftest import (BrokenTz, OffsetlessTz, WideTz, audit_count, insert_asset, insert_category,
    insert_customer, insert_depot, raises_code, run_cli_json, seed_cli)
from kitward import booking_funnel as funnel
from kitward.errors import NotFoundError, ValidationError; from kitward.store import Store
UTC = timezone.utc; BASE = datetime(2026, 1, 1, tzinfo=UTC)
STAGES = "created confirmed checked_out returned".split(); OUTCOMES = (
    "returned out cancelled expired confirmed_pending draft_pending".split())
STAGE_KEYS = ("stage count conversion_from_previous_percent "
              "conversion_from_created_percent drop_off_count drop_off_percent "
              "quoted_cents quoted_share_of_created_percent").split()
def M(m, d, h=9): return datetime(2026, m, d, h, tzinfo=UTC)
def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ") if t else None
def pct(part, total): return None if total <= 0 else float((Decimal(part * 100)
    / Decimal(total)).quantize(Decimal("0.01"), ROUND_HALF_UP))
def world(store):
    depots = {c: insert_depot(store, c) for c in "NORTH SOUTH EAST".split()}
    cats = {c: insert_category(store, c) for c in "POWER LIFT EMPTYCAT".split()}
    assets = {code: (insert_asset(store, code, depots[d], cats[c]), d, c) for code, d, c in
              [p.split(":") for p in "GEN-1:NORTH:POWER DRILL-1:NORTH:LIFT "
                                     "SAW-1:SOUTH:LIFT VAN-1:SOUTH:POWER".split()]}
    customers = {f"CUST-{i}": (insert_customer(store, f"CUST-{i}", blocked=int(i == 3)), i == 3)
                 for i in range(1, 5)}; entries = []
    def ins(table, **cols):
        sql = f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        return int(store.connection.execute(sql, tuple(cols.values())).lastrowid or 0)
    def book(cust_no, status, created, starts, quoted, **kw):
        cust = f"CUST-{cust_no}"; confirmed, exit_, rental = (kw.get(k) for k in
            ("confirmed", "exit_", "rental")); charges, payments = kw.get("charges", ()), kw.get(
            "payments", ()); status = {"d": "draft", "c": "cancelled", "e": "expired",
            "cf": "confirmed", "f": "fulfilled"}[status]
        codes = [{"G": "GEN-1", "D": "DRILL-1", "S": "SAW-1", "V": "VAN-1"}[ch]
                 for ch in kw.get("lines", "")]
        rid = ins("reservations", customer_id=customers[cust][0], starts_at=stamp(starts),
                  ends_at=stamp(starts + timedelta(days=2)), status=status, quoted_cents=quoted,
                  deposit_cents=10000, created_at=stamp(created))
        for code in codes: ins("reservation_lines", reservation_id=rid,
            asset_id=assets[code][0], daily_rate_cents=10000, deposit_cents=50000)
        def audit(action, detail, at): ins("audit_log", actor="tester", action=action,
            entity="reservation", entity_id=rid, detail=detail, created_at=stamp(at))
        if confirmed: audit("reservation.confirmed", f"customer {cust}", confirmed)
        if exit_: audit("reservation." + {"c": "cancelled", "e": "expired"}[exit_[0]],
                        exit_[1], exit_[2])
        kinds = {"p": "payment", "w": "writeoff", "r": "refund"}; payments = tuple(
            (kinds[k], amt, note) for k, amt, note in payments)
        if rental:
            rental_id = ins("rentals", reservation_id=rid, checked_out_at=stamp(rental[0]),
                due_at=stamp(starts + timedelta(days=2)), returned_at=stamp(rental[1]),
                status=rental[3], deposit_held_cents=rental[2], created_at=stamp(rental[0]))
            for amount in charges: ins("charges", rental_id=rental_id, kind="rental",
                amount_cents=amount, created_at="2026-02-15T09:00:00Z")
            for kind, amount, note in payments: ins("payments", customer_id=customers[cust][0],
                rental_id=rental_id, kind=kind, amount_cents=amount, note=note,
                created_at="2026-02-20T09:00:00Z")
        settled = sum(-amt if kind == "refund" and not note.lower().startswith("deposit refund")
                      else 0 if kind == "refund" else amt for kind, amt, note in payments)
        refunded = sum(amt for kind, amt, note in payments if kind == "refund"
                       and note.lower().startswith("deposit refund"))
        entries.append(dict(zip(("id customer name blocked status created starts quoted deposit "
            "lines confirmed_at exit_detail rental billed settled refunded").split(),
            (rid, cust, f"Customer {cust}", customers[cust][1], status, created, starts, quoted,
             10000, sorted((assets[c][1], c, assets[c][2]) for c in codes), confirmed,
             exit_[1] if exit_ else "", rental, sum(charges), settled, refunded))))
    book(3, "d", M(3, 3), M(3, 4), 0); book(1, "c", M(1, 6), M(1, 10), 30000, lines="SG",
        confirmed=M(1, 6, 10), exit_=("c", "was confirmed", M(1, 9))); book(2, "c", M(1, 7),
        M(1, 9), 5000, lines="S", exit_=("c", "was draft", M(1, 8)))
    book(2, "e", M(2, 1), M(2, 3), 15000, lines="V",
         exit_=("e", "was confirmed, window ended", M(2, 5)))
    book(3, "e", M(2, 2), M(2, 4), 4000, lines="D", exit_=("e", "garbage detail", M(2, 6)))
    book(3, "cf", M(2, 3), M(2, 20), 3000, lines="D", confirmed=M(2, 4)); book(1, "c", M(3, 1),
        M(3, 5), 8000, lines="D", confirmed=M(3, 1, 12))
    book(2, "f", M(2, 5), M(2, 13), 10000, lines="G", confirmed=M(2, 5, 15),
         rental=(M(2, 13, 10), None, 50000, "out"), charges=(10000, -500),
         payments=(("p", 4000, ""), ("w", 500, "")))
    book(2, "f", M(2, 6), M(2, 14), 7000, rental=(M(2, 14, 8), M(2, 16, 8), 20000, "returned"),
         charges=(7000, -1000), payments=(("p", 6000, ""), ("r", 500, ""),
         ("r", 20000, "Deposit Refund rental"), ("r", 300, "deposit refunds x")))
    book(1, "c", M(2, 7), M(2, 9), 11000, lines="S", rental=(M(2, 9), M(2, 11), 0, "out"),
         charges=(11000,), payments=(("p", 11000, ""),))
    book(3, "d", M(2, 8), M(2, 10), 6000, lines="V", rental=(M(2, 10), None, 10000, "returned"),
         charges=(6000,))
    book(2, "f", M(3, 2), M(3, 4), 12345, lines="VS", confirmed=M(3, 2),
         rental=(M(3, 4), M(3, 6), 30000, "returned"), charges=(12345,),
         payments=(("p", 12345, ""),))
    ins("payments", customer_id=customers["CUST-1"][0], rental_id=None, kind="payment",
        amount_cents=999999, note="", created_at="2026-02-20T09:00:00Z")  # unlinked
    return entries
def derive(e):
    rental = e["rental"]; out, back = (rental[0], rental[1]) if rental else (None, None)
    confirmed = (e["status"] in ("confirmed", "fulfilled") or e["confirmed_at"] or rental
                 or e["exit_detail"].split(",")[0] == "was confirmed")
    reached = dict(zip(STAGES, (True, bool(confirmed), rental is not None, back is not None)))
    outcome = ("returned" if back else "out" if rental else e["status"]
               if e["status"] in ("cancelled", "expired") else "confirmed_pending"
               if e["status"] in ("confirmed", "fulfilled") else "draft_pending")
    head = e["exit_detail"].split(",")[0]; exit_from = ({"was draft": "draft",
        "was confirmed": "confirmed"}.get(head, "confirmed" if confirmed else "draft")
        if outcome in ("cancelled", "expired") else None)
    def between(a, b): return int((a - b).total_seconds()) if a and b else None
    return {**e, "reached": reached, "outcome": outcome, "exit_from": exit_from, "out": out,
        "furthest": next(s for s in reversed(STAGES) if reached[s]), "back": back,
        "depot": e["lines"][0][0] if e["lines"] else None, "held": rental[2] if rental else 0,
        "category": e["lines"][0][2] if e["lines"] else None,
        "missing_audit": bool(confirmed) and e["confirmed_at"] is None,
        "status_mismatch": bool(rental) and e["status"] != "fulfilled",
        "rental_mismatch": bool(rental) and (rental[3] == "returned") != bool(back),
        "to_confirm": between(e["confirmed_at"], e["created"]), "hire": between(back, out),
        "confirm_checkout": between(out, e["confirmed_at"]), "offset": between(out, e["starts"]),
        "to_checkout": between(out, e["created"])}
def summary(rows):
    c = {s: sum(r["reached"][s] for r in rows) for s in STAGES}
    rates = {k: tuple(v.split(":")) for k, v in {
        "confirmation_rate": "confirmed:created", "checkout_rate": "checked_out:confirmed",
        "return_rate": "returned:checked_out", "overall_conversion": "returned:created"}.items()}
    return {**{f"{s}_count": c[s] for s in STAGES}, **{f"{k}_percent": pct(c[a], c[b])
        for k, (a, b) in rates.items()}, "quoted_cents": sum(r["quoted"] for r in rows),
        "returned_quoted_cents": sum(r["quoted"] for r in rows if r["reached"]["returned"])}
def test_seeded_sweep_exact_model(store: Store) -> None:
    ents, rng, before = world(store), random.Random(13), audit_count(store)
    seen = set(); cnt = dict.fromkeys(("empty", "truncated", "unattributed", "mismatch"), 0)
    for _ in range(160):
        start = BASE + timedelta(days=rng.randint(0, 55), hours=rng.choice((0, 9)))
        end = start + timedelta(days=rng.randint(20, 70))  # cohort window
        cust, depot, cat, limit = [rng.choice([None, None] + x) for x in (
            [f"CUST-{i}" for i in range(1, 5)], "NORTH SOUTH EAST".split(),
            "POWER LIFT EMPTYCAT".split(), [1, 1, 3, 14, 1000])]
        rep = funnel.funnel_report(store, start, end, customer_code=cust, depot_code=depot,
                                   category_code=cat, limit=limit)
        rows = sorted((derive(e) for e in ents if start <= e["created"] < end),
                      key=lambda r: (r["created"], r["id"]))
        for key, wanted in (("customer", cust), ("depot", depot), ("category", cat)):
            rows = [r for r in rows if wanted is None or r[key] == wanted]
        assert (rep["starts_at"], rep["ends_at"]) == (stamp(start), stamp(end))
        assert rep["filters"] == dict(zip(("customer_code", "depot_code", "category_code"),
                                          (cust, depot, cat)))
        stages, previous = [], len(rows)
        for index, stage in enumerate(STAGES):
            members = [r for r in rows if r["reached"][stage]]; quoted = sum(
                r["quoted"] for r in members); drop = 0 if index == 0 else previous - len(members)
            stages.append((stage, len(members), None if index == 0 else pct(len(members), previous),
                pct(len(members), len(rows)), drop, None if index == 0 else pct(drop, previous),
                quoted, pct(quoted, sum(r["quoted"] for r in rows)))); previous = len(members)
        assert [tuple(row[k] for k in STAGE_KEYS) for row in rep["stages"]] == stages
        assert {o: (row["count"], row["share_percent"], row["quoted_cents"])
                for o, row in rep["outcomes"].items()} == {o: (
            len(m := [r for r in rows if r["outcome"] == o]), pct(len(m), len(rows)),
            sum(r["quoted"] for r in m)) for o in OUTCOMES}
        billed, settled = sum(r["billed"] for r in rows), sum(r["settled"] for r in rows)
        sums = {k: sum(r[k] for r in rows) for k in
                "deposit held refunded missing_audit status_mismatch rental_mismatch".split()}
        assert rep["totals"] == {**summary(rows), "billed_cents": billed, "settled_cents": settled,
            "asset_line_count": sum(len(r["lines"]) for r in rows),
            "unattributed_count": sum(r["depot"] is None for r in rows),
            "deposit_cents": sums["deposit"], "outstanding_linked_cents": billed - settled,
            "deposit_held_cents": sums["held"], "deposit_refunded_cents": sums["refunded"],
            "missing_confirmation_audit_count": sums["missing_audit"],
            "status_rental_mismatch_count": sums["status_mismatch"],
            "rental_status_mismatch_count": sums["rental_mismatch"],
            **{f"{o}_from_{origin}_count": sum(r["outcome"] == o and r["exit_from"] == origin
               for r in rows) for o in "cancelled expired".split()
               for origin in "draft confirmed".split()}}
        pairs = [p.split(":") for p in ("seconds_to_confirm:to_confirm "
            "seconds_confirm_to_checkout:confirm_checkout seconds_to_checkout:to_checkout "
            "checkout_offset_seconds:offset hire_seconds:hire").split()]  # timing fields
        for name, key in pairs:  # exact count/total/min/max; mean/median/p90 pinned in unit suite
            values = [r[key] for r in rows if r[key] is not None]; got = rep["timing"][name]
            assert (got["count"], got["total_seconds"], got["min_seconds"], got["max_seconds"]) == (
                len(values), sum(values), min(values, default=None), max(values, default=None))
        by_customer = [{"customer_code": code, "customer_name": (m := [r for r in rows
                        if r["customer"] == code])[0]["name"], "blocked": m[0]["blocked"],
                        **summary(m)} for code in {r["customer"] for r in rows}]
        by_customer.sort(key=lambda r: (-r["created_count"], r["customer_code"]))
        assert rep["by_customer"] == by_customer and rep["customer_count"] == len(by_customer)
        for field, key in (("by_depot", "depot"), ("by_category", "category")):
            assert rep[field] == [{f"{key}_code": n, **summary([r for r in rows
                if (r[key] or "unattributed") == n])}
                for n in sorted({r[key] or "unattributed" for r in rows})]
        assert rep["by_created_month"] == [{"month": m, **summary(
            [r for r in rows if r["created"].strftime("%Y-%m") == m])}
            for m in sorted({r["created"].strftime("%Y-%m") for r in rows})]
        selected = rows[:limit] if limit else rows
        keys = ("reservation_id customer_code status outcome exit_from furthest_stage asset_codes "
                "depot_code category_code quoted_cents deposit_cents billed_cents settled_cents "
                "created_at starts_at confirmed_at checked_out_at returned_at").split()
        assert rep["bookings"] == [dict(zip(keys, (r["id"], r["customer"], r["status"],
            r["outcome"], r["exit_from"], r["furthest"], [x[1] for x in r["lines"]], r["depot"],
            r["category"], r["quoted"], r["deposit"], r["billed"], r["settled"],
            stamp(r["created"]), stamp(r["starts"]), stamp(r["confirmed_at"]),
            stamp(r["out"]), stamp(r["back"])))) for r in selected]
        assert rep["booking_count"] == len(selected)
        assert rep["truncated"] is (len(selected) < len(rows))
        seen.update(o for o, row in rep["outcomes"].items() if row["count"])
        cnt["empty"] += rep["totals"]["created_count"] == 0; cnt["truncated"] += rep["truncated"]
        cnt["unattributed"] += rep["totals"]["unattributed_count"] > 0; cnt["mismatch"] += (
            rep["totals"]["status_rental_mismatch_count"] > 0)
    assert seen == set(OUTCOMES) and audit_count(store) == before
    assert all(v >= 3 for v in cnt.values()), cnt
def test_boundaries_validation_and_single(store: Store) -> None:
    ents, start, end = world(store), M(2, 1), M(3, 1); rep = funnel.funnel_report(store, start, end)
    ids = [row["reservation_id"] for row in rep["bookings"]]
    feb, mar = (next(e["id"] for e in ents if e["created"] == M(m, 1)) for m in (2, 3))
    assert feb in ids and mar not in ids  # half-open cohort
    assert funnel.funnel_report(store, "2026-02-01T10:00:00+01:00",
                                "2026-03-01T10:00:00+01:00") == rep  # offset spelling
    single = funnel.customer_funnel(store, " CUST-2 ", start, end)
    assert single == {"starts_at": rep["starts_at"], "ends_at": rep["ends_at"], **next(
        r for r in funnel.funnel_report(store, start, end, customer_code="CUST-2")["by_customer"])}
    assert funnel.funnel_rows(rep) == [{k: row[k] for k in STAGE_KEYS} for row in rep["stages"]]
    for args, kwargs, code in (  # precedence: start, end, window, limit, cust, depot, cat
            ((end, start), {"limit": 0}, "bad_window"),
            ((start, end), {"limit": 0, "customer_code": "NOPE"}, "bad_int"),
            ((start, end), {"customer_code": "NOPE", "depot_code": "NOPE"}, "customer_not_found"),
            ((start, end), {"depot_code": "NOPE", "category_code": "NOPE"}, "depot_not_found")):
        error = NotFoundError if code.endswith("_not_found") else ValidationError
        with raises_code(error, code): funnel.funnel_report(store, *args, **kwargs)  # type: ignore
    for bad_limit in (0, 1001, True, 1.5, "2", 10**5000):
        with raises_code(ValidationError, "bad_int"): funnel.funnel_report(store, start, end,
            limit=bad_limit)  # type: ignore[arg-type]
    for bad in ("2026-02-01T09:00:00.500Z", "2026-02-01T09:00:00,500Z", "2026-02-01T09:00:00",
                "2026-02-01", "", "x" * 5000, None, 20260201, datetime(2026, 2, 1),
                *(datetime(2026, 2, 1, tzinfo=t()) for t in (OffsetlessTz, BrokenTz, WideTz)),
                datetime(2026, 2, 1, 9, 0, 0, 500000, tzinfo=UTC)):
        for args in ((bad, end), (start, bad)):
            with raises_code(ValidationError, "bad_time") as caught: funnel.funnel_report(
                store, *args)  # type: ignore[arg-type]
            assert len(str(caught.value)) < 300
    with raises_code(NotFoundError, "customer_not_found"):
        funnel.customer_funnel(store, "NOPE", start, end)
def test_cli_law(tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "kitward.db"); seed_cli(db, capsys, category=("POWER", "Power"),
        assets=(("GEN-1", "Generator", "100.00", "500.00", "1000.00"),))
    window = "--from 2026-02-01T00:00:00Z --to 2026-03-01T00:00:00Z".split()
    code, payload = run_cli_json(db, capsys, "report", "booking-funnel", *window)
    assert code == 0 and payload["totals"]["created_count"] == 0 and payload["bookings"] == []
    code, rows = run_cli_json(db, capsys, "report", "booking-funnel-rows", *window,
                              "--depot", "MAIN", "--limit", "1")
    assert code == 0 and [row["stage"] for row in rows] == STAGES
    for extra, want_code, error in ((("--depot", "EAST"), 1, "depot_not_found"),
                                    (("--limit", "0"), 2, "bad_int")):
        code, payload = run_cli_json(db, capsys, "report", "booking-funnel", *window, *extra)
        assert code == want_code and payload["error"] == error
    code, payload = run_cli_json(db, capsys, "report", "booking-funnel", "--from",
        "2026-03-01T00:00:00Z", "--to", "2026-02-01T00:00:00Z")
    assert code == 2 and payload["error"] == "bad_window"
