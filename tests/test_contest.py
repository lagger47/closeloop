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
