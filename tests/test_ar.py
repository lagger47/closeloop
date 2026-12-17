"""Tests for the multi-dimensional AR analytics engine (ar.py)."""

from __future__ import annotations

import pandas as pd
import pytest

from closeloop import ar


def _mapping():
    return {
        "amount": "Amount in USD", "customer_no": "Account", "customer": "Name 1",
        "document_no": "Document Number", "doc_type": "Document Type",
        "overdue_flag": "Overdue / Current-Future", "region": "Region", "plant": "Plant",
        "default_type": "invoice", "collectible": ["invoice"],
        "rules": [
            {"label": "Credit memo", "type": "credit", "match": "any",
             "when": [{"column": "Document Type", "op": "in", "value": ["DG"]}]},
            {"label": "Deduction", "type": "deduction", "match": "any",
             "when": [{"column": "Document Type", "op": "in", "value": ["DA"]}]},
            {"label": "Payment", "type": "payment", "match": "any",
             "when": [{"column": "Document Type", "op": "in", "value": ["DZ"]}]},
        ],
    }


def _analyst_map():
    return {
        "100": {"customer_no": "100", "customer": "Acme", "credit_analyst": "Alice",
                "dispute_analyst": "Dana", "email": "a@x.com"},
        "200": {"customer_no": "200", "customer": "Globex", "credit_analyst": "Bob",
                "dispute_analyst": "Dana", "email": "b@x.com"},
    }


def _snap(rows):
    cols = ["Account", "Name 1", "Document Number", "Document Type",
            "Overdue / Current-Future", "Region", "Plant", "Amount in USD"]
    return pd.DataFrame(rows, columns=cols)


def test_credit_analyst_rollup_splits_current_and_past_due():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 400],
        ["200", "Globex", "INV3", "DR", "Overdue", "EU", "P2", 600],
    ])
    rep = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="credit_analyst")
    rows = {r["name"]: r for r in rep["rows"]}
    assert rows["Alice"]["open"] == 1400
    assert rows["Alice"]["past_due"] == 400
    assert abs(rows["Alice"]["pastdue_pct"] - 400 / 1400) < 1e-9
    assert rows["Bob"]["open"] == 600
    assert rows["Bob"]["past_due"] == 600
    assert rep["team"]["open"] == 2000
    assert rep["team"]["past_due"] == 1000


def test_collection_is_the_day_on_day_drop_attributed_to_the_prior_owner():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 400],
    ])
    day2 = _snap([  # INV2 fully paid, INV1 partially
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 700],
    ])
    rep = ar.run([("2026-01-01", day1), ("2026-01-02", day2)], _mapping(), _analyst_map(),
                 dimension="credit_analyst")
    row = {r["name"]: r for r in rep["rows"]}["Alice"]
    assert row["collected"] == 700  # 300 off INV1 (current) + 400 INV2 (past due)
    assert row["collected_pastdue"] == 400
    assert row["collected_current"] == 300
    assert rep["has_prior"] is True


def test_deductions_resolved_is_the_drop_in_the_open_deduction_book():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "DED1", "DA", "Current", "NA", "P1", -300],
        ["200", "Globex", "DED2", "DA", "Current", "EU", "P2", -200],
    ])
    day2 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["200", "Globex", "DED2", "DA", "Current", "EU", "P2", -200],  # DED1 resolved
    ])
    rep = ar.run([("2026-01-01", day1), ("2026-01-02", day2)], _mapping(), _analyst_map(),
                 dimension="dispute_analyst")
    row = {r["name"]: r for r in rep["rows"]}["Dana"]
    assert row["deductions"] == 200  # DED2 still open (positive magnitude)
    assert row["deductions_resolved"] == 300  # DED1 drop
    assert rep["team"]["deductions"] == 200
    assert rep["team"]["deductions_resolved"] == 300


def test_dimension_switch_and_top_n():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["200", "Globex", "INV2", "DR", "Overdue", "EU", "P2", 600],
        ["200", "Globex", "INV3", "DR", "Current", "EU", "P3", 300],
    ])
    rep = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="region")
    names = {r["name"] for r in rep["rows"]}
    assert names == {"NA", "EU"}
    top = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="plant", top_n=1)
    assert len(top["rows"]) == 1
    assert top["rows"][0]["name"] == "P1"  # biggest open


def test_filters_narrow_the_book():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["200", "Globex", "INV2", "DR", "Overdue", "EU", "P2", 600],
    ])
    rep = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="credit_analyst",
                 filters=[{"column": "region", "op": "in", "value": ["EU"]}])
    assert rep["team"]["open"] == 600
    assert {r["name"] for r in rep["rows"]} == {"Bob"}


def test_classification_preview_and_collectible_book():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "CR1", "DG", "Current", "NA", "P1", -100],
        ["100", "Acme", "DED1", "DA", "Current", "NA", "P1", -50],
    ])
    frame, _ = ar.parse_snapshot(day1, _mapping(), _analyst_map(), "2026-01-01")
    pv = ar.preview(frame, _mapping())
    by = {r["type"]: r for r in pv["types"]}
    assert by["invoice"]["collectible"] is True
    assert by["credit"]["collectible"] is False
    assert by["deduction"]["collectible"] is False
    # Total AR = the whole amount column (net of the credit memo and deduction): 1000 - 100 - 50 = 850.
    rep = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="credit_analyst")
    assert rep["team"]["open"] == 850
    assert rep["team"]["credits"] == 100       # bifurcations reported alongside, not subtracted twice
    assert rep["team"]["deductions"] == 50


def test_past_due_detected_even_when_aging_column_is_not_mapped():
    """Management's rule: past due = anything not current and not future. Even if the aging column
    was never mapped, the engine discovers it so past due is never silently zero."""
    df = pd.DataFrame({
        "Account": ["100", "100", "200", "200"],
        "Name 1": ["Acme", "Acme", "Globex", "Globex"],
        "Document Type": ["DR", "DR", "DR", "DR"],
        "Amount in USD": [1000, 500, 300, 200],
        "Aging State": ["Current-Future", "Overdue", "91-120", "Not yet due"],
    })
    mapping = {"amount": "Amount in USD", "customer_no": "Account", "customer": "Name 1",
               "doc_type": "Document Type", "default_type": "invoice", "collectible": ["invoice"]}
    frame, _notes = ar.parse_snapshot(df, mapping, {}, "2026-01-01")
    # 500 (Overdue) + 300 (91-120) are past due; 1000 + 200 are current/future
    assert round(frame["past"].sum()) == 800
    assert round(frame["cur"].sum()) == 1200


def test_promise_to_pay_detected_from_free_text_status():
    """Collectors type a free-text status like 'Set to pay' / 'PTP'. The engine flags those open
    items as promise-to-pay and surfaces them account-level (customer, analyst, amount, status)."""
    df = pd.DataFrame({
        "Account": ["100", "100", "200", "300"],
        "Name 1": ["Acme", "Acme", "Globex", "Initech"],
        "Document Type": ["DR", "DR", "DR", "DR"],
        "Overdue / Current-Future": ["Overdue", "Overdue", "Overdue", "Current"],
        "Amount in USD": [1000, 400, 600, 900],
        "Collection Status": ["SET TO PAY", "Dunning letter sent", "Promise to pay", "No response"],
    })
    mapping = {
        "amount": "Amount in USD", "customer_no": "Account", "customer": "Name 1",
        "doc_type": "Document Type", "overdue_flag": "Overdue / Current-Future",
        "status": "Collection Status", "default_type": "invoice", "collectible": ["invoice"],
    }

    rep = ar.run([("2026-01-01", df)], mapping, _analyst_map(), dimension="credit_analyst")
    assert rep["has_ptp"] is True
    items = {it["customer_no"]: it for it in rep["ptp_items"]}
    # only the two flagged open items are promises: Acme's 1000 (SET TO PAY) and Globex's 600 (Promise to pay)
    assert set(items) == {"100", "200"}
    assert round(items["100"]["amount"]) == 1000 and "SET TO PAY" in items["100"]["status"]
    assert round(items["200"]["amount"]) == 600
    assert sum(round(it["amount"]) for it in rep["ptp_items"]) == 1600

    # the same promises flow into the leadership pack used by the exports
    lead = ar.leadership([("2026-01-01", df)], mapping, _analyst_map())
    assert lead["has_ptp"] is True and len(lead["ptp_items"]) == 2


def test_no_promise_to_pay_section_without_a_status_column():
    """With no status column mapped, has_ptp is False and no PTP items are produced — the section
    simply doesn't appear rather than showing empty."""
    df = _snap([["100", "Acme", "INV1", "DR", "Overdue", "NA", "P1", 1000]])
    rep = ar.run([("2026-01-01", df)], _mapping(), _analyst_map())
    assert rep["has_ptp"] is False and rep["ptp_items"] == []


def test_total_ar_equals_the_whole_amount_column():
    """Total AR must equal SUM(amount) across every row, netting credits and deductions — so the
    headline ties to Excel. Here: 1000 + 500 - 120 - 80 = 1300."""
    df = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 500],
        ["200", "Globex", "CM1", "DG", "Current", "EU", "P2", -120],
        ["200", "Globex", "DD1", "DA", "Current", "EU", "P2", -80],
    ])
    rep = ar.run([("2026-01-01", df)], _mapping(), _analyst_map())
    assert round(rep["team"]["open"]) == 1300
    assert round(sum(r["open"] for r in rep["rows"])) == 1300  # the breakdown ties back to the total


def test_leadership_pack_has_every_layout_section():
    rows = [["100", "Acme", f"I{i}", "DR", "Current" if i % 2 else "Overdue", "NA", f"P{i % 3}", 1000 + i]
            for i in range(12)]
    d1 = _snap(rows)
    d2 = _snap([["100", "Acme", f"I{i}", "DR", "Current", "NA", f"P{i % 3}", 500 + i] for i in range(12)])
    lead = ar.leadership([("2026-01-01", d1), ("2026-01-02", d2)], _mapping(), _analyst_map())
    for key in ("overall", "credit_analysts", "trend"):
        assert lead[key]
    assert lead["trend"][-1]["open"] is not None
    assert lead["overall"]["pastdue_pct"] is not None


def test_unassigned_bucket_never_ranks_first():
    """A catch-all (unassigned/unmapped) bucket is often the biggest line, but ranking it #1 is
    noise — it must sink to the bottom so the real, mapped names rank from the top."""
    day = _snap([
        ["300", "BigCo", "I1", "DR", "Current", "NA", "P1", 5000],   # customer 300 isn't mapped → (unassigned)
        ["100", "Acme", "I2", "DR", "Current", "NA", "P1", 1000],    # Alice
        ["200", "Globex", "I3", "DR", "Overdue", "EU", "P2", 900],   # Bob
    ])
    rep = ar.run([("2026-01-01", day)], _mapping(), _analyst_map(), dimension="credit_analyst")
    rows = rep["rows"]
    assert rows[0]["name"] != ar._BLANK            # unassigned is NOT first despite the largest AR
    assert rows[-1]["name"] == ar._BLANK           # it sinks to the bottom
    real = [r for r in rows if r["name"] != ar._BLANK]
    assert [r["name"] for r in real] == ["Alice", "Bob"]  # real names ranked largest → smallest
    assert real[0]["rank"] == 1


def test_breakdowns_are_ranked_and_rank_shows_in_the_exports():
    rows = [["100", "Acme", f"I{i}", "DR", "Current" if i % 2 else "Overdue", "NA", f"P{i % 3}", 1000 + i]
            for i in range(12)]
    d1 = _snap(rows)
    d2 = _snap([["100", "Acme", f"I{i}", "DR", "Current", "NA", f"P{i % 3}", 500 + i] for i in range(12)])
    lead = ar.leadership([("2026-01-01", d1), ("2026-01-02", d2)], _mapping(), _analyst_map())
    plants = lead["plants"]
    assert plants and plants[0]["rank"] == 1
    reals = [p for p in plants if p["name"] != ar._BLANK]
    assert all(reals[i]["open"] >= reals[i + 1]["open"] for i in range(len(reals) - 1))  # largest → smallest
    html = ar.to_html(lead, "Halcyon")
    assert '<th class="l">#</th>' in html           # the rank column is visible in the report
    xlsx = ar.to_excel(lead, "Halcyon")
    assert xlsx[:2] == b"PK"                          # a real .xlsx workbook (zip) is produced


def test_report_survives_cross_day_amount_header_drift():
    """Daily ERP exports drift: a space in the header, or a renamed amount column on an older
    day, must not blank the whole dashboard. The latest day's total stays correct either way."""
    rows = [
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 400],
    ]
    clean_day2 = _snap([["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 700]])

    # (a) trailing/casing drift on the older file → matched by folded header, totals unchanged.
    d1 = _snap(rows).rename(columns={"Amount in USD": " Amount In USD "})
    rep = ar.run([("2026-01-01", d1), ("2026-01-02", clean_day2)], _mapping(), _analyst_map())
    assert rep["team"]["open"] == 700  # latest day values correctly, no crash

    # (b) the amount column renamed outright on the older file → re-found by name overlap.
    d1b = _snap(rows).rename(columns={"Amount in USD": "Open Amount in USD"})
    rep_b = ar.run([("2026-01-01", d1b), ("2026-01-02", clean_day2)], _mapping(), _analyst_map())
    assert rep_b["team"]["open"] == 700

    # (c) a day with no amount column at all is skipped with a note, not fatal.
    broken = _snap(rows).drop(columns=["Amount in USD"])
    rep_c = ar.run([("2026-01-01", broken), ("2026-01-02", clean_day2)], _mapping(), _analyst_map())
    assert rep_c["team"]["open"] == 700
    assert any("skipped" in n for n in rep_c.get("notes", []))


def test_collections_split_by_aging_bucket_and_baseline_attainment():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 500],
    ])
    day2 = _snap([  # INV1 (current) paid in full, INV2 (past due) paid in full
        ["100", "Acme", "INVX", "DR", "Current", "NA", "P1", 200],
    ])
    rep = ar.run([("2026-01-01", day1), ("2026-01-02", day2)], _mapping(), _analyst_map(),
                 dimension="credit_analyst", baseline={"basis": "open", "pct": 0.5, "overrides": {}})
    row = {r["name"]: r for r in rep["rows"]}["Alice"]
    by = row["collected_by_bucket"]
    assert round(by["Current"]) == 1000 and round(by["Past due"]) == 500
    # target = 50% of today's open (INVX 200) = 100; collected 1500 -> attainment 15x
    assert round(row["target"]) == 100
    assert round(row["attainment"]) == 15
    assert rep["team"]["collected_by_bucket"]["Past due"] == 500


def test_analyst_report_gives_daily_bucketed_detail():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Overdue", "NA", "P1", 900],
        ["200", "Globex", "INV2", "DR", "Current", "EU", "P2", 600],
    ])
    day2 = _snap([
        ["200", "Globex", "INV2", "DR", "Current", "EU", "P2", 600],  # Alice's INV1 collected
    ])
    det = ar.analyst_report([("2026-01-01", day1), ("2026-01-02", day2)], _mapping(), _analyst_map(),
                            "credit_analyst", "Alice")
    assert det["name"] == "Alice"
    assert len(det["daily"]) == 2
    last = det["daily"][-1]
    assert round(last["collected"]) == 900
    assert round(last["by_bucket"]["Past due"]) == 900
    assert det["customers"] and det["customers"][0]["name"] == "Acme"


def test_explore_covers_every_dimension_with_day_over_day_prev():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 500],
        ["200", "Globex", "INV3", "DR", "Overdue", "EU", "P2", 800],
    ])
    day2 = _snap([  # Acme's INV2 (past due) collected; Globex unchanged
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["200", "Globex", "INV3", "DR", "Overdue", "EU", "P2", 800],
    ])
    snaps = [("2026-01-01", day1), ("2026-01-02", day2)]
    res = ar.explore(snaps, _mapping(), _analyst_map())
    assert res["kind"] == "explore"
    assert res["as_of"] == "2026-01-02" and res["compare"] == "2026-01-01"
    keys = {d["key"] for d in res["dimensions"]}
    # both the varying report dimensions (region) and mapped ones (credit_analyst) get a block
    assert {"credit_analyst", "region"} <= keys
    reg = next(d for d in res["dimensions"] if d["key"] == "region")
    na = next(r for r in reg["rows"] if r["name"] == "NA")
    # NA book fell 500 (the collection); prev carries the comparison day's level
    assert round(na["open"]) == 1000 and round(na["prev"]["open"]) == 1500
    assert round(na["collected"]) == 500
    # every measure the Explore UI can chart is present on a row
    assert {"open", "past_due", "collected", "deductions", "attainment"} <= set(na)


def test_reconciliation_ties_total_ar_to_the_raw_amount_column():
    day1 = _snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],   # invoice
        ["100", "Acme", "INV2", "DR", "Overdue", "NA", "P1", 500],    # invoice
        ["200", "Globex", "CM1", "DG", "Current", "EU", "P2", -120],  # credit memo (negative)
        ["200", "Globex", "DD1", "DA", "Current", "EU", "P2", -80],   # deduction (negative)
    ])
    rep = ar.run([("2026-01-01", day1)], _mapping(), _analyst_map(), dimension="credit_analyst")
    rec = rep["reconciliation"]
    # Total AR headline = the whole amount column (nets credit memo + deduction) = SUM(amount) in Excel.
    assert round(rec["amount_total"]) == 1300 == round(rep["team"]["open"])
    # the invoice book (collectible subset) is shown as a bifurcation, not as the headline
    assert round(rec["book"]) == 1500
    # the per-type lines account for every row and sum to the column total
    assert sum(x["rows"] for x in rec["types"]) == rec["total_rows"] == 4
    assert round(sum(x["amount"] for x in rec["types"])) == round(rec["amount_total"])
    invoice = next(x for x in rec["types"] if x["type"] == "invoice")
    assert invoice["in_book"] and round(invoice["amount"]) == 1500
    assert all(not x["in_book"] for x in rec["types"] if x["type"] in ("credit", "deduction"))


def test_explore_compare_defaults_and_clamps():
    day1 = _snap([["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 100]])
    res = ar.explore([("2026-01-01", day1)], _mapping(), _analyst_map())
    assert res["compare"] is None and res["has_prior"] is False  # single day → nothing to compare


def test_analyst_map_parsing_handles_float_customer_numbers_and_dispute_fallback():
    df = pd.DataFrame({
        "Customer": [19000000.0, 19000001],
        "Credit Analyst": ["Alice", "Bob"],
        "Dispute Analyst": ["Dana", None],
        "Analyst Email": ["a@x.com", "b@x.com"],
    })
    m = ar.parse_analyst_map(df)
    assert m["19000000"]["credit_analyst"] == "Alice"
    assert m["19000000"]["dispute_analyst"] == "Dana"
    assert m["19000001"]["dispute_analyst"] == "Bob"  # falls back to credit analyst


def test_insights_block_is_present_and_the_waterfall_reconciles():
    d1 = _snap([["100", "Acme", f"I{i}", "DR", "Overdue" if i % 3 == 0 else "Current", "NA", f"P{i % 3}", 2000 + i]
                for i in range(15)])
    d2 = _snap([["100", "Acme", f"I{i}", "DR", "Overdue" if i % 4 == 0 else "Current", "NA", f"P{i % 3}", 1500 + i]
                for i in range(15)])
    rep = ar.leadership([("2026-01-01", d1), ("2026-01-02", d2)], _mapping(), _analyst_map(), currency="USD")
    ins = rep["insights"]
    assert set(ins) >= {"narrative", "movement", "ratios", "risk"}
    assert ins["narrative"]["headline"] and ins["narrative"]["bullets"]
    mv = ins["movement"]
    assert mv["has_prior"] is True
    # opening − collections + net new & adjustments = closing (reconciles by construction)
    assert abs((mv["opening"] - mv["collected"] + mv["net_new"]) - mv["closing"]) < 0.01
    r = ins["ratios"]
    assert 0 <= r["pastdue_pct"] <= 1 and r["n_customers"] >= 1
    assert isinstance(ins["risk"]["rising_pastdue"], list)


def test_insights_single_day_has_no_prior_movement():
    day = _snap([["100", "Acme", "I1", "DR", "Overdue", "NA", "P1", 1000]])
    rep = ar.leadership([("2026-01-01", day)], _mapping(), _analyst_map())
    mv = rep["insights"]["movement"]
    assert mv["has_prior"] is False and mv["opening"] is None and mv["closing"] is not None


def test_month_dates_are_the_calendar_month_up_to_the_selected_day():
    days = ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-05", "2026-12-09"]
    assert ar._month_dates(days, "2026-12-05") == ["2026-12-01", "2026-12-02", "2026-12-05"]
    assert ar._month_dates(days, "2026-11-30") == ["2026-11-30"]


def test_month_to_date_collected_sums_the_month_day_over_day_flows():
    from closeloop import builder
    from closeloop.sample_data import generate_analyst_map, generate_ar

    snaps = generate_ar(days=10)
    mapping = ar.suggest_mapping(builder.profile(snaps[0][1]))
    amap = ar.parse_analyst_map(generate_analyst_map())
    dates, _parsed, _coll, detail, _res, _b, _n = ar._prepare(snaps, mapping, amap)
    last = dates[-1]
    expected = sum(float(detail[d]["collected"].sum()) for d in dates if d[:7] == last[:7] and d <= last)
    rep = ar.run(snaps, mapping, amap, as_of=last)
    assert rep["team"]["collected_mtd"] == pytest.approx(expected)
    assert rep["team"]["collected_mtd"] >= rep["team"]["collected"] > 0
    assert rep["team"]["month"] == last[:7]
    # every breakdown row carries the month-to-date figures, and they add up to the team figure
    assert sum(r["collected_mtd"] for r in rep["rows"]) == pytest.approx(expected)
    assert sum(c["collected_mtd"] for c in rep["customers"]) == pytest.approx(expected)
    lead = ar.leadership(snaps, mapping, amap, as_of=last)
    assert lead["overall"]["collected_mtd"] == pytest.approx(expected)
    assert sum(r["collected_mtd"] for r in lead["credit_analysts"]) == pytest.approx(expected)
    assert sum(r["collected_pastdue_mtd"] for r in lead["credit_analysts"]) == pytest.approx(
        lead["overall"]["collected_pastdue_mtd"])


def test_deductions_resolved_break_down_by_reason_with_blanks_left_as_no_reason():
    def with_reason(df, reasons):
        df = df.copy()
        df["Reason Code"] = reasons
        return df

    day1 = with_reason(_snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
        ["100", "Acme", "DED1", "DA", "Current", "NA", "P1", -300],
        ["200", "Globex", "DED2", "DA", "Current", "EU", "P2", -200],
    ]), ["", "Pricing", ""])
    day2 = with_reason(_snap([
        ["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
    ]), [""])  # DED1 and DED2 both cleared today
    mapping = {**_mapping(), "reason_code": "Reason Code"}
    rep = ar.run([("2026-01-01", day1), ("2026-01-02", day2)], mapping, _analyst_map(),
                 as_of="2026-01-02")
    assert rep["team"]["deductions_resolved"] == 500
    lead = ar.leadership([("2026-01-01", day1), ("2026-01-02", day2)], mapping, _analyst_map(),
                         as_of="2026-01-02")
    assert lead["has_reason"] is True
    by_reason = {r["deduction_reason"]: r for r in lead["reasons"]}
    assert by_reason["Pricing"]["resolved"] == 300
    assert by_reason[ar.NO_REASON]["resolved"] == 200          # the blank reason is kept, not dropped
    assert sum(r["resolved"] for r in lead["reasons"]) == 500
    assert sum(r["resolved_mtd"] for r in lead["dispute_reasons"]) == 500
    # without a reason column mapped, the section is switched off rather than shown as all "No reason"
    assert ar.leadership([("2026-01-01", day1), ("2026-01-02", day2)], _mapping(), _analyst_map(),
                         as_of="2026-01-02")["has_reason"] is False


def test_leaders_survive_a_day_with_no_deductions_resolved():
    """Regression: the month trend / leaders crashed (KeyError) when the selected day resolved no
    deductions but earlier days in the month did — common in real data."""
    def with_reason(df, reasons):
        df = df.copy()
        df["Reason Code"] = reasons
        return df

    day1 = with_reason(_snap([["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 1000],
                              ["100", "Acme", "DED1", "DA", "Current", "NA", "P1", -300]]), ["", "Pricing"])
    day2 = with_reason(_snap([["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 900]]), [""])   # DED1 cleared
    day3 = with_reason(_snap([["100", "Acme", "INV1", "DR", "Current", "NA", "P1", 900]]), [""])   # nothing cleared
    mapping = {**_mapping(), "reason_code": "Reason Code"}
    snaps = [("2026-01-02", day1), ("2026-01-05", day2), ("2026-01-06", day3)]
    lead = ar.leadership(snaps, mapping, _analyst_map(), as_of="2026-01-06")
    assert lead["reasons"] == [{"deduction_reason": "Pricing", "resolved": 0.0, "resolved_mtd": 300.0}]
    assert lead["dispute_reasons"][0]["resolved_mtd"] == 300.0
    assert lead["month"]["days_uploaded"] == 3
    # and a day with zero AR doesn't break the % changes
    empty = _snap([["100", "Acme", "INV9", "DR", "Current", "NA", "P1", 0.001]])
    ar.leadership([("2026-01-02", empty), ("2026-01-05", day2)], mapping, _analyst_map())


def test_contest_ranks_by_share_of_portfolio_not_by_size():
    # $100M book collects $20M of past due (20%); $50M book collects $20M (40%) -> the smaller book wins
    rows = [{"name": "Big", "opening_open": 100e6, "collected_pastdue_mtd": 20e6, "pastdue_collected_pct_mtd": 0.2},
            {"name": "Small", "opening_open": 50e6, "collected_pastdue_mtd": 20e6, "pastdue_collected_pct_mtd": 0.4},
            {"name": "New", "opening_open": 0.0, "collected_pastdue_mtd": 0.0, "pastdue_collected_pct_mtd": None}]
    ranked = ar.contest_ranked(rows, "credit_analyst")
    assert [r["name"] for r in ranked] == ["Small", "Big", "New"] and [r["rank"] for r in ranked] == [1, 2, 3]
    assert rows[0].get("rank") is None                        # the input rows are not touched
    disp = [{"name": "D1", "deductions_resolved_pct_mtd": 0.5, "deductions_resolved_mtd": 10.0},
            {"name": "D2", "deductions_resolved_pct_mtd": 0.9, "deductions_resolved_mtd": 1.0}]
    assert [r["name"] for r in ar.contest_ranked(disp, "dispute_analyst")] == ["D2", "D1"]


def test_contest_rates_are_month_to_date_share_of_the_opening_book():
    """The user's example: same past-due amount collected, smaller portfolio -> higher rate -> ranks first.
    Dispute analysts: share of their deduction book resolved this month."""
    day1 = _snap([["100", "Acme", "A1", "DR", "Overdue", "NA", "P1", 100],       # Alice: 100 past due
                  ["200", "Globex", "B1", "DR", "Overdue", "EU", "P2", 50],      # Bob:    50 past due
                  ["100", "Acme", "D1", "DA", "Current", "NA", "P1", -40]])      # Dana: 40 deductions open
    day2 = _snap([["100", "Acme", "A1", "DR", "Overdue", "NA", "P1", 90],
                  ["200", "Globex", "B1", "DR", "Overdue", "EU", "P2", 40],
                  ["100", "Acme", "D1", "DA", "Current", "NA", "P1", -40]])
    day3 = _snap([["100", "Acme", "A1", "DR", "Overdue", "NA", "P1", 80],        # Alice collected 20 MTD
                  ["200", "Globex", "B1", "DR", "Overdue", "EU", "P2", 30]])     # Bob 20 MTD; D1 resolved
    snaps = [("2026-01-02", day1), ("2026-01-05", day2), ("2026-01-06", day3)]
    rep = ar.run(snaps, _mapping(), _analyst_map(), dimension="credit_analyst")
    rows = {r["name"]: r for r in rep["rows"]}
    assert rows["Alice"]["collected_pastdue_mtd"] == 20 and rows["Bob"]["collected_pastdue_mtd"] == 20
    # past due collected ÷ opening portfolio: Alice 20 / (100 − 40 deduction) , Bob 20 / 50
    assert rows["Alice"]["pastdue_collected_pct_mtd"] == pytest.approx(20 / 60)
    assert rows["Bob"]["pastdue_collected_pct_mtd"] == pytest.approx(0.4)    # smaller book -> ranks above Alice
    assert rep["team"]["pastdue_collected_pct_mtd"] == pytest.approx(40 / 110)
    disp = {r["name"]: r for r in ar.run(snaps, _mapping(), _analyst_map(), dimension="dispute_analyst")["rows"]}
    assert disp["Dana"]["deductions_resolved_mtd"] == 40 and disp["Dana"]["deductions_resolved_pct_mtd"] == 1.0
    lead = ar.leadership(snaps, _mapping(), _analyst_map())
    got = {r["name"]: r["pastdue_collected_pct_mtd"] for r in lead["credit_analysts"]}
    assert got["Bob"] == pytest.approx(0.4) and got["Alice"] == pytest.approx(20 / 60)


def test_collections_after_an_upload_gap_are_timed_against_the_due_date():
    """The real-data case: uploads on 12-01 and 12-11 only. An invoice that was "Future" on 12-01 and
    fell due on 12-05 was paid on time — it must not read as an early payment from the Future bucket."""
    m = {**_mapping(), "due_date": "Net Due Date"}

    def snap(rows):
        cols = ["Account", "Name 1", "Document Number", "Document Type", "Overdue / Current-Future",
                "Region", "Plant", "Amount in USD", "Net Due Date"]
        return pd.DataFrame(rows, columns=cols)

    d1 = snap([["100", "Acme", "ONTIME", "DR", "Future", "NA", "P1", 500, "2026-12-05"],   # falls due in the gap
               ["100", "Acme", "EARLY", "DR", "Future", "NA", "P1", 300, "2026-12-30"],    # still not due on 12-11
               ["200", "Globex", "LATE", "DR", "Overdue", "EU", "P2", 200, "2026-11-01"],  # already past due
               ["200", "Globex", "OPEN", "DR", "Overdue", "EU", "P2", 100, "2026-11-10"]])
    d2 = snap([["200", "Globex", "OPEN", "DR", "Overdue", "EU", "P2", 100, "2026-11-10"]])
    snaps = [("2026-12-01", d1), ("2026-12-11", d2)]
    lead = ar.leadership(snaps, m, _analyst_map())
    co = lead["collections"]
    timing = {t["key"]: t["amount"] for t in co["timing"]}
    assert timing == {"late": 200, "on_time": 500, "early": 300}
    assert sum(timing.values()) == co["kpis"]["collected_mtd"] == 1000
    # the 12-11 upload carries ten days of collections, and says so; 12-01 is the baseline
    days = {d["date"]: d for d in co["days"]}
    assert days["2026-12-11"]["gap_days"] == 10 and days["2026-12-11"]["since"] == "2026-12-01"
    assert days["2026-12-01"]["baseline"] and days["2026-12-01"]["collected"] is None
    # of the 300 past due at month start, 200 has been cleared
    op = co["opening_pastdue"]
    assert op["opening_past_due"] == 300 and op["cleared"] == 200 and op["pct"] == pytest.approx(2 / 3)
    # without a due date the app can't tell on time from early, and says so
    no_due = ar.leadership([(d, f.drop(columns=["Net Due Date"])) for d, f in snaps], _mapping(), _analyst_map())
    assert {t["key"]: t["amount"] for t in no_due["collections"]["timing"]} == {"late": 200, "not_due": 800}


def test_months_of_history_are_not_loaded_for_todays_view():
    """Scalability: days older than this month and the last 30 days are never read for the report on
    the latest day — their loaders must not be called — so months of uploads don't pile into memory."""
    from datetime import date, timedelta

    calls: list[str] = []
    start = date(2026, 6, 1)
    days = [(start + timedelta(days=i)).isoformat() for i in range(0, 190, 2)]   # ~6 months, every other day

    def loader(d, amt):
        def load():
            calls.append(d)
            return _snap([["100", "Acme", "INV1", "DR", "Overdue", "NA", "P1", amt],
                          ["100", "Acme", f"INV-{d}", "DR", "Current", "NA", "P1", 500]])
        return load

    snaps = [(d, loader(d, 1000 - i)) for i, d in enumerate(days)]
    rep = ar.run(snaps, _mapping(), _analyst_map())
    assert rep["as_of"] == days[-1]
    oldest_read = min(calls)
    assert oldest_read >= (date.fromisoformat(days[-1]) - timedelta(days=34)).isoformat()   # window + the upload before it
    assert len(set(calls)) < 25 and len(days) > 90
    lead = ar.leadership(snaps, _mapping(), _analyst_map())
    assert lead["as_of"] == days[-1] and min(calls) >= (date.fromisoformat(days[-1]) - timedelta(days=34)).isoformat()   # window + the upload before it


def _cfo_snap(rows):
    cols = ["Account", "Name 1", "Document Number", "Document Type", "Overdue / Current-Future",
            "Region", "Plant", "Amount in USD", "Collection Status"]
    return pd.DataFrame(rows, columns=cols)


def test_cfo_view_breaks_each_plant_down_by_customer_and_tracks_promises():
    """The Summary view: per plant, per customer — AR, past due, disputes and promises — plus whether the
    promises on the month's opening book were paid, and cash collected on a promise this month."""
    m = {**_mapping(), "status": "Collection Status"}
    d0 = _cfo_snap([  # last upload of January = the February opening book
        ["100", "Acme", "INV1", "DR", "Overdue", "NA", "P1", 1000, "Promise to pay"],
        ["100", "Acme", "INV2", "DR", "Current", "NA", "P1", 500, ""],
        ["100", "Acme", "DED1", "DA", "Overdue", "NA", "P1", -200, ""],
        ["200", "Globex", "INV3", "DR", "Overdue", "EU", "P2", 800, "PTP"],
        ["200", "Globex", "DED2", "DA", "Overdue", "EU", "P2", -150, ""],
    ])
    d1 = _cfo_snap([  # Acme pays its promised invoice; Globex's promise is not kept; Globex DED2 resolved
        ["100", "Acme", "INV2", "DR", "Current", "NA", "P1", 500, "Set to pay"],
        ["100", "Acme", "DED1", "DA", "Overdue", "NA", "P1", -200, ""],
        ["200", "Globex", "INV3", "DR", "Overdue", "EU", "P2", 800, "PTP"],
        ["200", "Globex", "INV4", "DR", "Overdue", "EU", "P1", 300, ""],
    ])
    snaps = [("2026-01-31", d0), ("2026-02-02", d1)]
    out = ar.cfo(snaps, m, _analyst_map(), group="plant")
    assert out["group"] == "plant" and out["month_start"] == "2026-01-31"
    g = {r["name"]: r for r in out["groups"]}
    assert set(g) == {"P1", "P2"}
    p1 = g["P1"]
    assert round(p1["open"]) == 500 - 200 + 300
    assert round(p1["deductions"]) == 200 and p1["deductions_items"] == 1
    assert round(p1["ptp"]) == 500 and round(p1["ptp_current"]) == 500
    assert round(p1["collected_mtd"]) == 1000 and round(p1["collected_on_promise_mtd"]) == 1000
    assert round(p1["promised_open"]) == 1000 and round(p1["promised_kept"]) == 1000 and p1["promise_kept_pct"] == 1.0
    cust = {c["name"]: c for c in p1["customers"]}
    assert set(cust) == {"Acme", "Globex"} and round(cust["Globex"]["past_due"]) == 300
    assert p1["reasons"] and p1["ptp_by_bucket"]
    p2 = g["P2"]
    assert round(p2["deductions_resolved_mtd"]) == 150 and round(p2["deductions"]) == 0
    assert round(p2["promised_open"]) == 800 and p2["promised_kept"] == 0 and p2["promise_kept_pct"] == 0.0
    t = out["total"]
    assert round(t["promised_open"]) == 1800 and round(t["promised_kept"]) == 1000
    # customers across plants, with the change since the month start
    c = {r["name"]: r for r in out["customers"]}
    assert round(c["Globex"]["open"]) == 1100 and round(c["Globex"]["open_vs_start"]) == 1100 - 650
    assert c["Globex"]["groups"] == 2
    assert [r["name"] for r in out["movers"]["past_due_up"]] == ["Globex"]
    assert out["trend"]["dates"] == ["2026-01-31", "2026-02-02"]
    assert {r["name"] for r in out["trend"]["customers"]} == {"Acme", "Globex"}
    # filters narrow everything; an unknown group falls back to plant
    f = ar.cfo(snaps, m, _analyst_map(), group="nope", filters=[{"column": "plant", "op": "in", "value": ["P2"]}])
    assert f["group"] == "plant" and [r["name"] for r in f["groups"]] == ["P2"]
    assert round(f["total"]["open"]) == 800
