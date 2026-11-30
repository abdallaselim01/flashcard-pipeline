"""call_chain returns the model that PRODUCED the answer: a stored answer is the one of the model that gave it, not of the model asked."""
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from flashcards import gateway

M38, M36 = "gemini-3.8-flash", "gemini-3.6-flash"


class Schema(BaseModel):
    a: int


class FakeReal:
    def __init__(self):
        self.calls = 0
        self.models = self

    def generate_content(self, *, model, contents, config=None, **kw):
        self.calls += 1
        return SimpleNamespace(text=json.dumps({"a": self.calls}), parsed=Schema(a=self.calls))


@pytest.fixture(autouse=True)
def real(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.delenv("GEMINI_API_KEY_FALLBACK", raising=False)
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "1")
    fake = FakeReal()
    monkeypatch.setattr(gateway, "_real_client", lambda: fake)
    return fake


def cfg():
    return SimpleNamespace(system_instruction="sys", response_schema=Schema, temperature=0, thinking_config=None)


def ask(models, log=None):
    client = gateway.make_client()

    def attempt(m):
        return client.models.generate_content(model=m, contents="the transcript", config=cfg()).parsed

    return gateway.call_chain(models, attempt, log or (lambda *a, **k: None))


def test_a_fresh_answer_is_the_model_that_was_asked(real):
    assert ask([M38]) == (M38, Schema(a=1))


def test_a_stored_answer_is_the_model_that_gave_it_not_the_one_asked(real):
    ask([M36])                                   # the fallback answers and its answer is stored
    lines = []
    model, result = ask([M38, M36], lines.append)   # the primary is asked, the stored answer comes back
    assert real.calls == 1 and result == Schema(a=1)
    assert model == M36
    assert any(f"a stored answer of {M36}" in line for line in lines)


def test_a_stored_answer_of_the_same_model_says_nothing_extra(real):
    ask([M38])
    lines = []
    assert ask([M38], lines.append)[0] == M38 and not any("stored answer" in line for line in lines)


def test_an_old_entry_that_does_not_record_its_model_is_not_trusted(real):
    path = gateway._cache_file("the transcript", cfg())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"text": json.dumps({"a": 7})}), encoding="utf-8")
    assert ask([M38]) == (M38, Schema(a=1)) and real.calls == 1        # unknown provenance: a real call instead


def test_a_stored_answer_of_a_model_that_left_the_chain_is_not_served(real, monkeypatch):
    ask([M36])                                                          # stored: produced by a flash model
    monkeypatch.setenv("GEMINI_MODELS", "gemini-4-hydrogen")            # the chain is switched to another model
    assert ask(["gemini-4-hydrogen"]) == ("gemini-4-hydrogen", Schema(a=2)) and real.calls == 2
    assert ask(["gemini-4-hydrogen"]) == ("gemini-4-hydrogen", Schema(a=2)) and real.calls == 2   # and now its own answer is the stored one


def test_the_answer_of_one_call_is_not_carried_into_the_next(real):
    ask([M36])
    assert ask([M38, M36])[0] == M36             # stored answer of the fallback
    assert ask([M38], None)[0] == M36            # the same request again: still the stored answer's model
    gateway.evict("the transcript", cfg())
    assert ask([M38])[0] == M38                  # a real call now: the model asked, not the previous call's
