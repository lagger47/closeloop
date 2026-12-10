import io
import json
import random
import time
from datetime import date, timedelta

import pandas as pd
import pytest

from closeloop.ingest import IngestError
from closeloop.recon import (
    BankResult,
    ingest_bank,
    ingest_cash_gl,
    norm_ref,
    reconcile,
    reconcile_files,
)
from closeloop.sample_data import generate_bank_sample


def csv(text: str) -> bytes:
    return text.strip().encode()


def row(i, d, amount, desc="", ref=""):
    return {"id": i, "date": d, "amount": amount, "description": desc, "ref": ref}


# --------------------------------------------------------------------------- ingestion


def test_signed_amount_with_title_rows_and_running_balance():
    r = ingest_bank(csv("""
Halcyon demo - statement
Account 1234

Transaction Date,Description,Reference,Amount,Balance
2026-11-02,ACH CREDIT NORTHWIND,INV-1,"1,000.00","11,000.00"
2026-11-03,CARD FEE,,(25.50),"10,974.50"
2026-11-04,CHEQUE PAID,004501,-500,"10,474.50"
"""), "bank.csv")
    assert [x["amount"] for x in r.rows] == [1000.0, -25.5, -500.0]
    assert r.rows[0] == {"id": "B1", "date": "2026-11-02", "amount": 1000.0, "description": "ACH CREDIT NORTHWIND",
                         "ref": "INV-1", "balance": 11000.0}
    assert r.opening_balance == 10000.0 and r.closing_balance == 10474.5
    assert r.period == "2026-11" and r.warnings == []


@pytest.mark.parametrize("header,line_in,line_out", [
    ("Date,Narrative,Debit,Credit", "05/11/2026,Receipt,,200", "06/11/2026,Rent,75,"),
    ("Date,Memo,Withdrawal,Deposit", "05/11/2026,Receipt,,200", "06/11/2026,Rent,75,"),
    ("Value Date,Details,Money out,Money in", "05/11/2026,Receipt,,200", "06/11/2026,Rent,75,"),
    ("Date,Details,Paid out,Paid in", "05/11/2026,Receipt,,200", "06/11/2026,Rent,75,"),
])
def test_split_columns_bank(header, line_in, line_out):
    r = ingest_bank(csv(f"{header}\n{line_in}\n{line_out}"), "stmt.csv")
    assert [x["amount"] for x in r.rows] == [200.0, -75.0]
    assert [x["date"] for x in r.rows] == ["2026-11-05", "2026-11-06"]


def test_gl_debit_is_money_in_and_opening_row():
    r = ingest_cash_gl(csv("""
Posting Date,JE Ref,Memo,Debit,Credit
2026-10-31,OB,Opening balance,5000.00,
2026-11-05,JE-1,Receipt,200.00,
2026-11-06,JE-2,Rent,,75.00
Total,,,200.00,75.00
"""), "gl.csv")
    assert [x["amount"] for x in r.rows] == [200.0, -75.0]
    assert r.opening_balance == 5000.0
    assert any("total" in w.lower() for w in r.warnings)
    assert r.rows[0]["ref"] == "JE-1" and r.rows[0]["id"] == "G1"


def test_bank_cr_dr_suffix_and_cheque_no_and_descending_order():
    r = ingest_bank(csv("""
Date;Particulars;Cheque No;Amount;Balance
03/11/2026;Rent;4502;75.00 DR;925.00
02/11/2026;Receipt;;200.00 CR;1000.00
"""), "stmt.csv")
    assert [x["amount"] for x in r.rows] == [200.0, -75.0]  # put back in date order
    assert r.rows[1]["ref"] == "4502"
    assert r.opening_balance == 800.0 and r.closing_balance == 925.0


def test_xlsx_bank_statement():
    df = pd.DataFrame({"Posted Date": [date(2026, 11, 3), date(2026, 11, 4)], "Payee": ["A", "B"],
                       "Debit": [None, 10.0], "Credit": [99.0, None]})
    buf = io.BytesIO()
    df.to_excel(buf, index=False)
    r = ingest_bank(buf.getvalue(), "stmt.xlsx")
    assert [(x["date"], x["amount"]) for x in r.rows] == [("2026-11-03", 99.0), ("2026-11-04", -10.0)]


def test_missing_columns_raise_helpful_errors():
    with pytest.raises(IngestError, match="date column"):
        ingest_bank(csv("Description,Amount\nx,1"), "b.csv")
    with pytest.raises(IngestError, match="amount column"):
        ingest_cash_gl(csv("Date,Description\n2026-11-01,x"), "g.csv")


def test_empty_and_blank_rows():
    with pytest.raises(IngestError):
        ingest_bank(b"", "b.csv")
    with pytest.raises(IngestError):
        ingest_bank(b"\n\n,,\n", "b.csv")
    with pytest.raises(IngestError, match="No usable"):
        ingest_bank(csv("Date,Description,Amount\n,,\n"), "b.csv")
    r = ingest_bank(csv("Date,Description,Amount\n2026-11-01,a,5\n,,\n\n2026-11-02,b,6\nnot a date,c,7"), "b.csv")
    assert [x["amount"] for x in r.rows] == [5.0, 6.0]
    assert any("no readable date" in w for w in r.warnings)


def test_norm_ref():
    assert norm_ref("INV-1042") == norm_ref("inv1042") == "inv1042"
    assert norm_ref("CHQ 004501") != norm_ref("4501")
    assert norm_ref("004501") == norm_ref("4501")
    assert norm_ref(None) == ""


# --------------------------------------------------------------------------- matching passes


def test_exact_reference_match_wins_over_nearer_amount():
    bank = [row("B1", "2026-11-20", -500.0, "CHEQUE PAID", "004501")]
    gl = [row("G1", "2026-11-19", -500.0, "Cheque 4502", "4502"), row("G2", "2026-11-02", -500.0, "Cheque 4501", "4501")]
    r = reconcile(bank, gl, "2026-11")
    m = r["matches"][0]
    assert m["rule"] == "exact" and m["gl"][0]["id"] == "G2" and m["confidence"] == 1.0
    assert r["unmatched_gl"][0]["id"] == "G1"


def test_amount_date_nearest_wins_one_to_one():
    bank = [row("B1", "2026-11-10", 100.0), row("B2", "2026-11-12", 100.0)]
    gl = [row("G1", "2026-11-11", 100.0), row("G2", "2026-11-13", 100.0), row("G3", "2026-11-25", 100.0)]
    r = reconcile(bank, gl, "2026-11")
    pairs = {(m["bank"][0]["id"], m["gl"][0]["id"]) for m in r["matches"]}
    assert {m["rule"] for m in r["matches"]} == {"amount_date"}
    assert len(pairs) == 2 and all(b != "B2" or g == "G2" for b, g in pairs)
    assert [x["id"] for x in r["unmatched_gl"]] == ["G3"]


def test_amount_date_respects_tolerance():
    bank = [row("B1", "2026-11-20", 100.0, "x")]
    gl = [row("G1", "2026-11-10", 100.0, "y")]
    assert reconcile(bank, gl, "2026-11")["matches"] == []
    assert reconcile(bank, gl, "2026-11", tolerance_days=10)["matches"][0]["rule"] == "amount_date"


def test_many_to_one_batched_deposit():
    bank = [row("B1", "2026-11-19", 6000.00, "COUNTER DEPOSIT")]
    gl = [row("G1", "2026-11-18", 1000.25), row("G2", "2026-11-18", 2000.50), row("G3", "2026-11-19", 2999.25),
          row("G4", "2026-11-18", 777.00), row("G5", "2026-11-18", -1000.00)]
    r = reconcile(bank, gl, "2026-11")
    m = r["matches"][0]
    assert m["rule"] == "many_to_one"
    assert sorted(g["id"] for g in m["gl"]) == ["G1", "G2", "G3"]
    assert {x["id"] for x in r["unmatched_gl"]} == {"G4", "G5"}


def test_many_to_one_four_lines_and_direction():
    bank = [row("B1", "2026-11-10", -400.0, "BATCH")]
    gl = [row(f"G{i}", "2026-11-10", -100.0) for i in range(1, 5)] + [row("G9", "2026-11-10", 50.0)]
    r = reconcile(bank, gl, "2026-11")
    assert r["matches"][0]["rule"] == "many_to_one" and len(r["matches"][0]["gl"]) == 4


def test_fuzzy_description_within_double_window():
    bank = [row("B1", "2026-11-13", -5601.29, "KESTREL LEGAL LLP RETAINER", "KL1")]
    gl = [row("G1", "2026-11-05", -5601.29, "Kestrel Legal LLP retainer November", "JE-7")]
    r = reconcile(bank, gl, "2026-11")
    assert r["matches"][0]["rule"] == "fuzzy" and r["matches"][0]["similarity"] >= 0.6
    gl2 = [row("G1", "2026-11-05", -5601.29, "Totally different words", "JE-7")]
    assert reconcile(bank, gl2, "2026-11")["matches"] == []


# --------------------------------------------------------------------------- classification & statement


def test_classification_statement_and_stale():
    bank = [row("B1", "2026-11-30", -12.0, "MONTHLY SERVICE CHARGE"), row("B2", "2026-11-30", 3.5, "Interest paid"),
            row("B3", "2026-11-15", 40.0, "Mystery credit"), row("B4", "2026-11-03", 100.0, "Receipt", "R1")]
    gl = [row("G1", "2026-11-03", 100.0, "Receipt", "R1"), row("G2", "2026-11-28", -60.0, "Cheque 9"),
          row("G3", "2026-11-29", 25.0, "Late receipt"), row("G4", "2026-11-10", 30.0, "Lost receipt"),
          row("G5", "2026-08-15", -9.0, "Old cheque")]
    r = reconcile(bank, gl, "2026-11", opening_bank=1000.0, opening_gl=1000.0)
    cat = {x["id"]: x["category"] for x in r["unmatched_bank"] + r["unmatched_gl"]}
    assert cat == {"B1": "bank fee", "B2": "interest", "B3": "unrecorded in GL", "G2": "outstanding cheque/payment",
                   "G3": "deposit in transit", "G4": "investigate", "G5": "outstanding cheque/payment"}
    st = r["statement"]
    assert st["bank_closing"] == 1000 + 100 + 40 + 3.5 - 12
    assert st["add_deposits_in_transit"] == 25.0 and st["less_outstanding_payments"] == 69.0
    assert st["adjusted_bank"] == st["bank_closing"] + 25 - 69
    assert st["add_bank_credits_not_in_gl"] == 43.5 and st["less_bank_charges_not_in_gl"] == 12.0
    assert st["gl_closing"] == pytest.approx(1000 + 100 - 60 + 25 + 30 - 9)
    assert st["difference"] == pytest.approx(st["adjusted_bank"] - st["adjusted_gl"])
    assert st["difference"] == pytest.approx(-30.0)  # the lost receipt
    checks = {c["key"]: c for c in r["checks"]}
    assert checks["stale"]["status"] == "warn" and "G5" in checks["stale"]["items"][0]
    assert checks["investigate"]["status"] == "warn"
    assert checks["difference"]["status"] == "fail"
    assert {c.keys() >= {"key", "label", "status", "detail", "items"} for c in r["checks"]} == {True}


def test_gl_closing_unknown_is_reported():
    r = reconcile([row("B1", "2026-11-03", 10.0, "x")], [row("G1", "2026-11-03", 10.0, "x")], "2026-11")
    st = r["statement"]
    assert st["gl_closing"] is None and st["difference"] is None and st["adjusted_gl"] is None
    assert any("GL closing balance not provided" in n for n in st["notes"])
    assert st["bank_closing"] is None
    assert next(c for c in r["checks"] if c["key"] == "difference")["status"] == "info"


def test_given_balances_and_running_balance_rollforward():
    bank = [dict(row("B1", "2026-11-03", 10.0, "x"), balance=110.0), dict(row("B2", "2026-11-04", -5.0, "y"), balance=105.0)]
    gl = [row("G1", "2026-11-03", 10.0, "x"), row("G2", "2026-11-04", -5.0, "y")]
    r = reconcile(bank, gl, "2026-11", opening_bank=100.0, gl_closing=105.0)
    st = r["statement"]
    assert st["bank_closing"] == 105.0 and st["bank_closing_source"] == "last running balance"
    assert st["difference"] == 0.0 and r["score"]["value"] >= 90
    assert next(c for c in r["checks"] if c["key"] == "rollforward")["status"] == "pass"
    r2 = reconcile(bank, gl, "2026-11", opening_bank=100.0, closing_bank=200.0, gl_closing=105.0)
    assert next(c for c in r2["checks"] if c["key"] == "rollforward")["status"] == "fail"


def test_rows_after_period_end_excluded():
    bank = [row("B1", "2026-11-03", 10.0, "x"), row("B2", "2026-12-02", 99.0, "late")]
    r = reconcile(bank, [row("G1", "2026-11-03", 10.0, "x")], "2026-11")
    assert r["kpis"]["bank_count"] == 1
    assert any("after the period end" in i for i in next(c for c in r["checks"] if c["key"] == "ingest")["items"])


def test_empty_inputs():
    r = reconcile([], [], "2026-11")
    assert r["kpis"]["match_rate"] is None and r["matches"] == []
    json.dumps(r, allow_nan=False)
    r = reconcile([{"date": None, "amount": 5}, {"date": "2026-11-01", "amount": float("nan")}], None, "2026-11")
    assert r["kpis"]["bank_count"] == 0


# --------------------------------------------------------------------------- planted demo


@pytest.fixture(scope="module")
def demo():
    b, g = generate_bank_sample()
    return reconcile_files((b, "Operating_2026-11.csv"), (g, "GL_cash_2026-11.csv"),
                           company_name="Halcyon Cloud Software (demo)")


def test_sample_files_shape():
    b, g = generate_bank_sample()
    br, gr = ingest_bank(b, "bank.csv"), ingest_cash_gl(g, "gl.csv")
    assert 110 <= len(br.rows) <= 130 and 110 <= len(gr.rows) <= 130
    assert br.opening_balance == gr.opening_balance == 1_450_000.0
    assert br.closing_balance is not None and br.period == "2026-11"
    assert generate_bank_sample() == (b, g)  # deterministic


def test_sample_planted_items(demo):
    r = demo
    assert r["period"] == "2026-11"
    ub = {x["category_key"]: x for x in r["unmatched_bank"]}
    assert sorted(x["category_key"] for x in r["unmatched_bank"]) == ["bank_fee", "interest", "transposition"]
    assert ub["bank_fee"]["amount"] == -85.0 and ub["interest"]["amount"] == 412.37
    assert ub["transposition"]["amount"] == -1250.0
    ug = r["unmatched_gl"]
    assert sorted(x["category_key"] for x in ug) == ["deposit_in_transit", "outstanding_payment",
                                                     "outstanding_payment", "transposition"]
    dit = next(x for x in ug if x["category_key"] == "deposit_in_transit")
    assert dit["date"] == "2026-11-30" and dit["amount"] == 18_400.0
    assert next(x for x in ug if x["category_key"] == "transposition")["amount"] == -1520.0
    assert all("Cheque" in x["description"] for x in ug if x["category_key"] == "outstanding_payment")

    rules = r["kpis"]["by_rule"]
    assert all(rules[k] >= 1 for k in ("exact", "amount_date", "many_to_one", "fuzzy"))
    batch = next(m for m in r["matches"] if m["rule"] == "many_to_one")
    assert len(batch["gl"]) == 3 and batch["bank"][0]["description"].startswith("COUNTER DEPOSIT")
    ref = next(m for m in r["matches"] if m["bank"][0]["ref"] == "INV-1042")
    assert ref["rule"] == "exact" and ref["gl"][0]["ref"] == "inv1042"
    cards = [m for m in r["matches"] if m["bank"][0]["description"].startswith("CARD SETTLEMENT")]
    assert len(cards) == 20 and all(m["rule"] == "amount_date" and m["days_apart"] == 3 for m in cards)
    assert next(m for m in r["matches"] if m["rule"] == "fuzzy")["bank"][0]["description"].startswith("KESTREL")


def test_sample_difference_is_transposition(demo):
    st = demo["statement"]
    assert st["difference"] == pytest.approx(270.0)
    assert st["add_deposits_in_transit"] == 18_400.0
    assert st["add_bank_credits_not_in_gl"] == 412.37 and st["less_bank_charges_not_in_gl"] == 85.0
    assert st["adjusted_bank"] == pytest.approx(st["bank_closing"] + 18_400 - st["less_outstanding_payments"])
    assert st["gl_closing_source"] == "opening + activity"
    checks = {c["key"]: c for c in demo["checks"]}
    assert checks["transposition"]["status"] == "fail" and "explains the whole difference" in checks["transposition"]["detail"]
    assert checks["rollforward"]["status"] == "pass"
    assert checks["bank_only"]["status"] == "warn"
    assert demo["kpis"]["difference"] == pytest.approx(270.0)
    assert demo["kpis"]["match_rate"] > 0.95
    assert 0 <= demo["score"]["value"] < 90
    n = demo["narrative"]
    assert "270.00" in n["headline"] and n["markdown"].startswith("**")
    assert {b["topic"] for b in n["bullets"]} >= {"matching", "difference", "transposition", "outstanding",
                                                  "in_transit", "bank_only"}
    assert all(b["tone"] in ("good", "neutral", "bad") for b in n["bullets"])


def test_result_is_strict_json(demo):
    text = json.dumps(demo, allow_nan=False)
    assert "NaN" not in text
    assert set(demo) >= {"matches", "unmatched_bank", "unmatched_gl", "statement", "kpis", "checks", "score",
                         "narrative"}


def test_bankresult_passthrough_keeps_warnings():
    br = BankResult(rows=[row("B1", "2026-11-03", 10.0, "x")], column_map={}, opening_balance=0.0, warnings=["w"])
    r = reconcile(br, [row("G1", "2026-11-03", 10.0, "x")], "2026-11", gl_closing=10.0)
    assert r["statement"]["bank_closing"] == 10.0 and r["statement"]["difference"] == 0.0
    assert "Bank: w" in r["warnings"]


# --------------------------------------------------------------------------- performance


def _random_rows(n, rng, prefix):
    start = date(2026, 11, 1)
    return [row(f"{prefix}{i}", (start + timedelta(days=rng.randint(0, 29))).isoformat(),
                round(rng.uniform(-20_000, 20_000), 2), f"payment {rng.randint(1, 500)}",
                f"R{rng.randint(1, 10**6)}" if rng.random() < 0.5 else "") for i in range(n)]


@pytest.mark.parametrize("overlap", [True, False])
def test_performance_2000_by_2000(overlap):
    rng = random.Random(3)
    gl = _random_rows(2000, rng, "G")
    if overlap:  # realistic: most bank lines mirror a GL line with a small lag
        bank = []
        for i, g in enumerate(gl):
            d = date.fromisoformat(g["date"]) + timedelta(days=rng.randint(0, 3))
            bank.append(row(f"B{i}", min(d, date(2026, 11, 30)).isoformat(), g["amount"], g["description"].upper(),
                            g["ref"] if rng.random() < 0.6 else ""))
        bank[:200] = _random_rows(200, rng, "X")
    else:  # worst case for the search passes: nothing lines up
        bank = _random_rows(2000, rng, "B")
    t = time.perf_counter()
    r = reconcile(bank, gl, "2026-11", opening_bank=0.0, opening_gl=0.0)
    assert time.perf_counter() - t < 3.0
    json.dumps(r, allow_nan=False)
    if overlap:
        assert r["kpis"]["matched_bank_count"] >= 1750
