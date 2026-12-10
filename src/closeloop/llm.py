"""Optional language-model layer (Hugging Face).

CloseLoop never needs a model to work. When one is configured it is used for
*wording* only: every figure is computed by the engine first, handed to the
model as facts, and the model's reply is checked number-by-number before it is
shown (see :func:`verify_numbers`). If anything fails, the verified offline
answer is used.

Configuration (environment variables):

``CLOSELOOP_LLM``            ``hf`` (Hugging Face Inference API), ``local`` (transformers on this
                             machine) or ``off``. Default: ``hf`` when ``HF_TOKEN`` is set, else ``off``.
``HF_TOKEN``                 Hugging Face access token (for ``hf``).
``CLOSELOOP_HF_MODEL``       Model for ``hf``. Default ``Qwen/Qwen2.5-7B-Instruct``.
``CLOSELOOP_HF_URL``         Chat-completions endpoint. Default the HF router (OpenAI compatible).
``CLOSELOOP_LOCAL_MODEL``    Model for ``local``. Default ``Qwen/Qwen2.5-0.5B-Instruct`` (CPU friendly).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_HF_MODEL = "Qwen/Qwen2.5-7B-Instruct"
DEFAULT_LOCAL_MODEL = "Qwen/Qwen2.5-0.5B-Instruct"
DEFAULT_HF_URL = "https://router.huggingface.co/v1/chat/completions"


class LLMError(RuntimeError):
    pass


class HFInferenceProvider:
    kind = "huggingface"

    def __init__(self, token: str, model: str = DEFAULT_HF_MODEL, url: str = DEFAULT_HF_URL, timeout: float = 45):
        self.token, self.model, self.url, self.timeout = token, model, url, timeout

    @property
    def name(self) -> str:
        return f"huggingface:{self.model}"

    def complete(self, messages: list[dict], max_tokens: int = 600, temperature: float = 0.2) -> str:
        body = json.dumps({"model": self.model, "messages": messages, "max_tokens": max_tokens,
                           "temperature": temperature}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST", headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310 - fixed https endpoint
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            raise LLMError(f"Hugging Face returned HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise LLMError(f"Could not reach Hugging Face: {exc}") from exc
        try:
            return data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("Unexpected response from Hugging Face") from exc


class LocalTransformersProvider:
    """Runs a small Hugging Face model in-process with ``transformers`` (optional dependency)."""

    kind = "local"

    def __init__(self, model: str = DEFAULT_LOCAL_MODEL):
        self.model = model
        self._pipe = None

    @property
    def name(self) -> str:
        return f"local:{self.model}"

    def _pipeline(self):
        if self._pipe is None:
            try:
                from transformers import pipeline  # type: ignore
            except ImportError as exc:
                raise LLMError("Install the 'ai' extra (transformers, torch) to run models locally.") from exc
            self._pipe = pipeline("text-generation", model=self.model)
        return self._pipe

    def complete(self, messages: list[dict], max_tokens: int = 600, temperature: float = 0.2) -> str:
        out = self._pipeline()(messages, max_new_tokens=max_tokens, do_sample=temperature > 0,
                               temperature=max(temperature, 1e-5), return_full_text=False)
        text = out[0]["generated_text"]
        if isinstance(text, list):  # chat-format output
            text = text[-1].get("content", "")
        return str(text).strip()


def get_provider(env: dict | None = None):
    env = os.environ if env is None else env
    mode = (env.get("CLOSELOOP_LLM") or ("hf" if env.get("HF_TOKEN") else "off")).lower()
    if mode == "hf" and env.get("HF_TOKEN"):
        return HFInferenceProvider(env["HF_TOKEN"], env.get("CLOSELOOP_HF_MODEL", DEFAULT_HF_MODEL),
                                   env.get("CLOSELOOP_HF_URL", DEFAULT_HF_URL))
    if mode == "local":
        return LocalTransformersProvider(env.get("CLOSELOOP_LOCAL_MODEL", DEFAULT_LOCAL_MODEL))
    return None


# --------------------------------------------------------------------------- grounding guard

_NUM = re.compile(r"(?<![A-Za-z])[-−]?\$?€?£?\d(?:[\d,]*\d)?(?:\.\d+)?\s?(?:%|bps|[KkMmBb](?![a-z]))?")


def _to_values(tok: str) -> list[float]:
    t = tok.strip().replace("−", "-").replace(",", "").replace("$", "").replace("€", "").replace("£", "")
    mult = 1.0
    if t.endswith("bps"):
        t, mult = t[:-3], 0.0001
    elif t.endswith("%"):
        t, mult = t[:-1], 0.01
    elif t[-1:] in "Kk":
        t, mult = t[:-1], 1e3
    elif t[-1:] in "Mm":
        t, mult = t[:-1], 1e6
    elif t[-1:] in "Bb":
        t, mult = t[:-1], 1e9
    try:
        v = float(t.strip()) * mult
    except ValueError:
        return []
    return [v, abs(v)]


def fact_numbers(facts: object) -> list[float]:
    """Every number that appears in the facts (raw values and their display forms)."""
    out: list[float] = []

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            out.extend([float(x), abs(float(x)), float(x) * 100, abs(float(x)) * 100])
        elif isinstance(x, str):
            for m in _NUM.finditer(x):
                for v in _to_values(m.group()):
                    out.extend([v, v * 100])
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)

    walk(facts)
    return out


def verify_numbers(text: str, facts: object, years_ok: bool = True) -> list[str]:
    """Return the numbers in ``text`` that cannot be traced to ``facts`` (within rounding)."""
    known = fact_numbers(facts)
    bad = []
    for m in _NUM.finditer(text):
        tok = m.group().strip()
        vals = _to_values(tok)
        if not vals:
            continue
        v = abs(vals[0])
        if v < 10 and "%" not in tok and "bps" not in tok:
            continue  # small counts ("3 accounts", "top 5") are fine
        if years_ok and re.fullmatch(r"(19|20)\d{2}", tok):
            continue
        tol = max(abs(v) * 0.012, 0.0006 if "%" in tok or "bps" in tok else 0.6)
        if not any(abs(abs(k) - v) <= tol for k in known):
            bad.append(tok)
    return bad
