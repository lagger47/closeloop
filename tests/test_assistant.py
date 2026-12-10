import json

import pytest

from closeloop import llm
from closeloop.assistant import answer_offline, ask, memo, memo_offline
from closeloop.engine import build_report
from closeloop.llm import (
    HFInferenceProvider,
    LLMError,
    LocalTransformersProvider,
    get_provider,
    verify_numbers,
)
from closeloop.sample_data import generate, register_snapshots
from closeloop.subledger import build_subledger_report


@pytest.fixture(scope="module")
def rep():
    return build_report(generate(), workspace_name="Halcyon")


@pytest.fixture(scope="module")
def ar():
    return build_subledger_report(register_snapshots("ar"), kind="ar", workspace_name="Halcyon AR")


@pytest.fixture(scope="module")
def ap():
    return build_subledger_report(register_snapshots("ap"), kind="ap", workspace_name="Halcyon AP")


@pytest.mark.parametrize("q,intent,has_chart", [
    ("Summarise this month", "summary", False), ("Why did EBITDA change?", "why", True), ("why did opex go up", "why", True),
    ("Top 5 expenses", "top", True), ("top 3 movers", "top", True), ("top revenue lines", "top", True),
    ("Show revenue trend", "lookup", True), ("what was revenue in june", "lookup", True), ("legal fees", "lookup", True),
    ("gross margin", "lookup", True), ("How are we doing vs budget?", "budget", False), ("ebitda vs budget", "budget", False),
    ("Any red flags?", "risks", False), ("outlook for next month", "forecast", True),
    ("Is the close ready to publish?", "readiness", True), ("payroll costs", "lookup", True), ("hello", "help", False),
    ("", "help", False), ("why did legal & professional change", "why", True), ("net income last month", "lookup", True),
])
def test_ledger_questions(rep, q, intent, has_chart):
    a = answer_offline(q, rep)
    assert a["intent"] == intent, a
    assert (a["chart"] is not None) == has_chart
    assert a["suggestions"]
    json.dumps(a)


def test_specific_answers(rep):
    assert "March" not in answer_offline("gross margin", rep)["answer"]
    june = answer_offline("what was revenue in june 2026", rep)
    assert "June 2026" in june["answer"] and june["chart"]["highlight"] is not None
    movers = answer_offline("top 3 movers", rep)
    assert "Bank" not in movers["answer"]
    why = answer_offline("Why did EBITDA change?", rep)
    assert "Professional fees" in why["answer"] and why["chart"]["diverging"]


@pytest.mark.parametrize("q,intent", [
    ("who owes us the most", "top"), ("show the aging", "aging"), ("quarry stone", "party"), ("DSO trend", "days"),
    ("expected collections", "forecast"), ("allowance", "allowance"), ("high risk customers", "risk"),
    ("summary", "summary"), ("total balance", "total"), ("blah", "help"),
])
def test_ar_questions(ar, q, intent):
    assert answer_offline(q, ar)["intent"] == intent


def test_ap_questions(ap):
    assert answer_offline("any duplicate bills?", ap)["intent"] == "duplicates"
    assert "PwC" in answer_offline("any duplicate bills?", ap)["answer"]
    assert answer_offline("payments due next week", ap)["intent"] == "forecast"


def test_memo_offline(rep, ar, ap):
    m = memo_offline(rep)
    assert "## Recommended actions" in m and "Audit & Accounting Fees" in m and "| Revenue |" in m
    assert "Quarry Stone" in memo_offline(ar)
    assert "duplicate" in memo_offline(ap)


class FakeProvider:
    name = "fake:model"
    kind = "fake"

    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    def complete(self, messages, max_tokens=600, temperature=0.2):
        self.calls.append(messages)
        if self.error:
            raise LLMError(self.error)
        return self.reply


def test_llm_answer_is_verified(rep):
    rev = rep["metrics"]["current"]["revenue"]
    good = FakeProvider(f"Revenue came in at ${rev / 1000:.1f}K this month, slightly ahead of October.")
    a = ask("what was revenue", rep, good)
    assert a["source"] == "fake:model" and a["verified"]
    assert "FACTS" in good.calls[0][1]["content"]

    bad = FakeProvider("Revenue was $9,999,999 this month.")
    b = ask("what was revenue", rep, bad)
    assert b["source"] == "closeloop-offline" and "not found" in b["llm_error"]

    err = ask("what was revenue", rep, FakeProvider(error="boom"))
    assert err["llm_error"] == "boom" and err["source"] == "closeloop-offline"
    assert ask("hello", rep, good)["source"] == "closeloop-offline"  # help never goes to the model


def test_llm_memo(rep):
    base = memo_offline(rep)
    assert memo(rep)["source"] == "closeloop-offline"
    ok = memo(rep, FakeProvider(base.replace("##", "###")))
    assert ok["verified"]
    assert memo(rep, FakeProvider(base + "\nAlso revenue will hit $87,654,321.")).get("llm_error")
    assert memo(rep, FakeProvider(error="down"))["llm_error"] == "down"


def test_verify_numbers():
    facts = {"revenue": 632206.39, "margin": 0.7508, "text": "DSO 41 days, 5.9% behind budget"}
    assert verify_numbers("Revenue $632.2K, margin 75.1%, DSO 41 days, 5.9% behind, in 2026, top 3", facts) == []
    assert verify_numbers("Revenue $700K", facts) == ["$700K"]
    assert verify_numbers("down -407 bps", {"x": -0.0407}) == []


def test_get_provider():
    assert get_provider({}) is None
    p = get_provider({"HF_TOKEN": "t", "CLOSELOOP_HF_MODEL": "m/x"})
    assert isinstance(p, HFInferenceProvider) and p.name == "huggingface:m/x"
    assert get_provider({"HF_TOKEN": "t", "CLOSELOOP_LLM": "off"}) is None
    assert isinstance(get_provider({"CLOSELOOP_LLM": "local"}), LocalTransformersProvider)


def test_hf_provider_http(monkeypatch):
    sent = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": " hi "}}]}).encode()

    def fake_urlopen(req, timeout):
        sent["auth"] = req.headers["Authorization"]
        sent["body"] = json.loads(req.data)
        return Resp()

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    p = HFInferenceProvider("secret", "org/model")
    assert p.complete([{"role": "user", "content": "x"}]) == "hi"
    assert sent["auth"] == "Bearer secret" and sent["body"]["model"] == "org/model"

    def boom(req, timeout):
        raise llm.urllib.error.URLError("no route")

    monkeypatch.setattr(llm.urllib.request, "urlopen", boom)
    with pytest.raises(LLMError):
        p.complete([])


def test_local_provider_without_transformers(monkeypatch):
    import builtins

    real = builtins.__import__

    def no_tf(name, *a, **k):
        if name == "transformers":
            raise ImportError
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_tf)
    with pytest.raises(LLMError, match="ai"):
        LocalTransformersProvider().complete([{"role": "user", "content": "x"}])


def test_local_provider_with_stub_pipeline():
    p = LocalTransformersProvider("tiny")
    p._pipe = lambda msgs, **kw: [{"generated_text": [{"role": "assistant", "content": " ok "}]}]
    assert p.complete([{"role": "user", "content": "x"}]) == "ok"


def test_api_ask_and_memo(client, demo_ws):
    wid = demo_ws["id"]
    assert client.get("/api/ai/status").json()["enabled"] is False
    a = client.post(f"/api/workspaces/{wid}/ask", json={"question": "Top 5 expenses"}).json()
    assert a["intent"] == "top" and a["chart"]["type"] == "bar"
    m = client.get(f"/api/workspaces/{wid}/memo").json()
    assert m["markdown"].startswith("# Halcyon")
    client.app.state.llm = FakeProvider("Revenue was $1.")
    a2 = client.post(f"/api/workspaces/{wid}/ask", json={"question": "revenue", "period": "2026-10"}).json()
    assert a2["source"] in ("fake:model", "closeloop-offline")
