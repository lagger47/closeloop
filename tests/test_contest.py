"""Collections contest engine: snapshot-diff collections, current/past split, ranking, week-on-week."""
import json

import pandas as pd

from closeloop import builder, contest
from closeloop.sample_data import generate_collections

MAP = {"analyst": "Analyst", "invoice": "Invoice", "amount": "Open", "due_date": "Due"}


def _snap(rows):
    return pd.DataFrame(rows, columns=["Analyst", "Invoice", "Due", "Open"])


def test_collections_are_the_drop_split_by_prior_aging():
    # inv1: A, overdue, fully paid; inv2: A, current, part paid; inv3: B, overdue, part paid.
    day1 = _snap([
        ["A", "inv1", "2026-05-01", 100.0],
        ["A", "inv2", "2026-07-01", 50.0],
        ["B", "inv3", "2026-05-15", 200.0],
    ])
    day2 = _snap([
        ["A", "inv2", "2026-07-01", 20.0],   # collected 30 from a current invoice
        ["B", "inv3", "2026-05-15", 150.0],  # collected 50 from an overdue invoice
    ])  # inv1 gone -> 100 collected, all past due
    rep = contest.run([("2026-06-09", day1), ("2026-06-10", day2)], MAP)

    assert rep["as_of"] == "2026-06-10" and rep["has_prior"]
    board = {r["analyst"]: r for r in rep["leaderboard"]}
    assert board["A"]["collected"] == 130.0
    assert board["A"]["collected_pastdue"] == 100.0 and board["A"]["collected_current"] == 30.0
    assert board["B"]["collected"] == 50.0 and board["B"]["collected_pastdue"] == 50.0
    # ranked by collected, ranks dense from 1
    assert [r["analyst"] for r in rep["leaderboard"]] == ["A", "B"]
    assert [r["rank"] for r in rep["leaderboard"]] == [1, 2]
    team = rep["team"]
    assert round(team["collected"]) == 180 and round(team["collected_pastdue"]) == 150
    json.dumps(rep, allow_nan=False)


def test_first_snapshot_has_no_collections():
    day1 = _snap([["A", "inv1", "2026-05-01", 100.0]])
    rep = contest.run([("2026-06-09", day1)], MAP)
    assert rep["has_prior"] is False
    assert all(r["collected"] == 0 for r in rep["leaderboard"])
    assert "first upload" in rep["narrative"]["headline"]


def test_demo_dataset_is_a_real_contest():
    snaps = generate_collections()
    mapping = contest.suggest_mapping(builder.profile(snaps[-1][1]))
    assert mapping["analyst"] == "Collections Analyst"
    assert mapping["amount"] == "Open Amount" and mapping["invoice"] == "Document"
    rep = contest.run(snaps, mapping)

    board = rep["leaderboard"]
    assert len(board) == 6
    collected = [r["collected"] for r in board]
    assert collected == sorted(collected, reverse=True)      # ranked
    assert [r["rank"] for r in board] == [1, 2, 3, 4, 5, 6]
    assert sum(collected) > 0 and rep["team"]["collected"] > 0
    # team total equals the sum of the board, and splits add up
    assert round(rep["team"]["collected"]) == round(sum(collected))
    for r in board:
        assert round(r["collected"], 2) == round(r["collected_current"] + r["collected_pastdue"], 2)
    # week-on-week present with rank movement, and the trend covers multiple days
    assert rep["wow"] and any(r["rank_delta"] for r in rep["wow"])
    assert len([p for p in rep["trend"]["points"] if p["total"] > 0]) >= 5
    json.dumps(rep, allow_nan=False)


def test_rules_classify_rows_and_only_invoices_count_as_the_book():
    # Two teams can identify the same row differently; here: doc type + posting key.
    cols = ["Analyst", "Invoice", "Due", "Open", "Doc Type", "PK"]
    rows = [
        ["A", "inv1", "2026-05-01", 100.0, "DR", "01"],   # invoice, overdue
        ["A", "cm1", "2026-07-01", -40.0, "DG", "11"],    # credit memo (not a collection)
        ["A", "ded1", "2026-07-01", -15.0, "DA", "17"],   # deduction
        ["B", "inv2", "2026-07-01", 200.0, "DR", "01"],   # invoice, current
    ]
    df = pd.DataFrame(rows, columns=cols)
    mapping = {
        "analyst": "Analyst", "invoice": "Invoice", "amount": "Open", "due_date": "Due",
        "default_type": "invoice", "collectible": ["invoice"],
        "rules": [
            {"label": "Credit memo", "type": "credit", "match": "all",
             "when": [{"column": "Doc Type", "op": "==", "value": "DG"}]},
            {"label": "Deduction", "type": "deduction", "match": "all",
             "when": [{"column": "Doc Type", "op": "==", "value": "DA"},
                      {"column": "PK", "op": "==", "value": "17"}]},
        ],
    }
    types = contest.classify(df, mapping)
    assert list(types) == ["invoice", "credit", "deduction", "invoice"]

    prev = pd.DataFrame(rows, columns=cols)  # same book one day earlier
    pos = contest.run([("2026-06-09", prev), ("2026-06-10", df)], mapping)
    board = {r["analyst"]: r for r in pos["leaderboard"]}
    # The book excludes the credit and deduction, so A's open book is just the 100 invoice.
    assert round(board["A"]["open"]) == 100
    # Credits/deductions are reported separately (as positive magnitudes), not as collections.
    assert round(board["A"]["credits"]) == 40 and round(board["A"]["deductions"]) == 15
    assert board["A"]["collected"] == 0.0 and board["B"]["collected"] == 0.0

    prev2 = contest.preview(df, mapping)
    kinds = {t["type"]: t for t in prev2["types"]}
    assert kinds["invoice"]["collectible"] and not kinds["credit"]["collectible"]
    assert kinds["invoice"]["rows"] == 2 and kinds["deduction"]["rows"] == 1
    json.dumps(pos, allow_nan=False)


def test_deductions_resolved_is_the_drop_in_the_deduction_book():
    cols = ["Analyst", "Invoice", "Due", "Open", "Doc Type"]
    mapping = {
        "analyst": "Analyst", "invoice": "Invoice", "amount": "Open", "due_date": "Due",
        "default_type": "invoice", "collectible": ["invoice"],
        "rules": [{"label": "Deduction", "type": "deduction", "match": "all",
                   "when": [{"column": "Doc Type", "op": "==", "value": "DA"}]}],
    }
    day1 = pd.DataFrame([
        ["A", "inv1", "2026-07-01", 500.0, "DR"],
        ["A", "ded1", "2026-07-01", -120.0, "DA"],   # open deduction
        ["A", "ded2", "2026-07-01", -80.0, "DA"],
    ], columns=cols)
    day2 = pd.DataFrame([
        ["A", "inv1", "2026-07-01", 500.0, "DR"],
        ["A", "ded2", "2026-07-01", -80.0, "DA"],    # ded1 (120) resolved, ded2 still open
    ], columns=cols)
    rep = contest.run([("2026-06-09", day1), ("2026-06-10", day2)], mapping)
    a = next(r for r in rep["leaderboard"] if r["analyst"] == "A")
    assert round(a["deductions"]) == 80           # outstanding deductions now (abs)
    assert round(a["deductions_resolved"]) == 120  # ded1 cleared day-on-day
    assert round(rep["team"]["deductions_resolved"]) == 120
    assert a["open"] == 500.0 and a["pastdue_pct"] is not None
    json.dumps(rep, allow_nan=False)


def test_match_any_and_membership_ops():
    df = pd.DataFrame(
        [["A", 10.0, "RV"], ["A", 20.0, "DZ"], ["A", 30.0, "ZZ"]],
        columns=["Analyst", "Open", "Doc Type"])
    mapping = {
        "analyst": "Analyst", "amount": "Open", "default_type": "invoice", "collectible": ["invoice"],
        "rules": [{"label": "Payment", "type": "payment", "match": "any",
                   "when": [{"column": "Doc Type", "op": "in", "value": ["DZ", "DP"]}]}],
    }
    assert list(contest.classify(df, mapping)) == ["invoice", "payment", "invoice"]


def test_bucket_columns_split_without_a_due_date():
    # A pre-bucketed customer-level dump (no invoice, no due date): current vs 90+ columns.
    cols = ["Analyst", "Customer", "Current", "90+"]
    d1 = pd.DataFrame([["A", "Acme", 100.0, 40.0], ["B", "Beta", 0.0, 80.0]], columns=cols)
    d2 = pd.DataFrame([["A", "Acme", 70.0, 10.0], ["B", "Beta", 0.0, 80.0]], columns=cols)
    mapping = {"analyst": "Analyst", "customer": "Customer", "buckets": ["Current", "90+"]}
    rep = contest.run([("2026-06-09", d1), ("2026-06-10", d2)], mapping)
    a = next(r for r in rep["leaderboard"] if r["analyst"] == "A")
    # Acme dropped 140 -> 80 = 60 collected; prior split 100 cur / 40 past -> 60*0.714 cur, 60*0.286 past
    assert round(a["collected"]) == 60
    assert a["collected_current"] > a["collected_pastdue"] > 0
