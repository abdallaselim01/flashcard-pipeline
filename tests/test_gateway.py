"""The gateway: one policy for what a failure of a model call means -- tested with a fake `attempt`, no network."""
import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from flashcards import gateway, models
from flashcards.gateway import QuotaExhausted, call_chain

M38, M36 = "gemini-3.8-flash", "gemini-3.6-flash"


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_API_KEY_FALLBACK", "fallback-key")
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(gateway.time, "sleep", waited.append)
    return waited


def e429(seconds):
    class Api429(Exception):
        code = 429
        details = {"error": {"details": [{"retryDelay": f"{seconds}s"}]}}
    return Api429("429 RESOURCE_EXHAUSTED")


def quiet(*a, **k):
    pass


# ---------------------------------------------------------------- classification

def test_classification():
    assert gateway.classify(e429(30)) == gateway.QUOTA
    assert gateway.classify(RuntimeError("429 RESOURCE_EXHAUSTED")) == gateway.QUOTA
    assert gateway.classify(RuntimeError("503 UNAVAILABLE. high demand")) == gateway.OVERLOADED
    assert gateway.classify(TimeoutError("read")) == gateway.OVERLOADED
    assert gateway.classify(ValueError("not json")) == gateway.BAD_OUTPUT
    assert gateway.classify(RuntimeError("something nobody classified")) == gateway.BAD_OUTPUT


# ---------------------------------------------------------------- the policy

def test_the_first_model_that_answers_wins():
    assert call_chain([M38, M36], lambda m: f"answer from {m}", quiet) == (M38, f"answer from {M38}")


def test_a_closed_pair_is_never_called():
    models.note_failure(e429(85229), M38)
    seen = []
    assert call_chain([M38, M36], lambda m: seen.append(m) or "ok", quiet) == (M36, "ok")
    assert seen == [M36]


def test_an_overloaded_chain_is_asked_again_at_once_until_it_answers(sleeps):
    calls = []

    def attempt(m):
        calls.append(m)
        if len(calls) < 40:
            raise RuntimeError("503 UNAVAILABLE. high demand")
        return "ok"

    assert call_chain([M38, M36], attempt, quiet) == (M36, "ok")
    assert len(calls) == 40
    assert len(sleeps) == 19 and all(2 <= s <= 4 for s in sleeps)       # only a short pause between passes


def test_a_short_rate_limit_is_waited_out_exactly_then_asked_again(sleeps, monkeypatch):
    clock = [1_000_000.0]                                                # sleeping must move time, or the wait never ends
    monkeypatch.setattr(gateway.time, "time", lambda: clock[0])
    monkeypatch.setattr(gateway.time, "sleep", lambda s: (sleeps.append(s), clock.__setitem__(0, clock[0] + s)))
    calls = []

    def attempt(m):
        calls.append(m)
        if len(calls) <= 4:                                              # both models on both keys
            raise e429(20)
        return "ok"

    assert call_chain([M38, M36], attempt, quiet)[1] == "ok"
    assert len(calls) == 5                                               # nothing was sent during the wait
    assert len(sleeps) == 1 and 19 < sleeps[0] <= 21.01


def test_a_closed_quota_on_every_key_raises_without_asking_again(sleeps):
    calls = []

    def attempt(m):
        calls.append(m)
        raise e429(85229)

    with pytest.raises(QuotaExhausted) as stop:
        call_chain([M38, M36], attempt, quiet)
    assert len(calls) == 4                                               # each pair was refused once, never again
    assert sleeps == []
    assert "QUOTA_EXHAUSTED" in str(stop.value)
    assert 85000 < stop.value.until - __import__("time").time() <= 85229


def test_a_closed_primary_switches_to_the_fallback_key_at_once(sleeps):
    keys_used = []

    def attempt(m):
        keys_used.append(gateway.current_key())
        if gateway.current_key() == "primary-key":
            raise e429(85229)
        return "ok"

    assert call_chain([M38, M36], attempt, quiet) == (M38, "ok")
    assert keys_used == ["primary-key", "primary-key", "fallback-key"]
    assert sleeps == []


def test_unusable_answers_are_retried_a_few_passes_then_raised(sleeps):
    calls = []

    def attempt(m):
        calls.append(m)
        raise ValueError("not json")

    with pytest.raises(RuntimeError, match="All models in fallback chain failed"):
        call_chain([M38, M36], attempt, quiet)
    assert len(calls) == 2 * gateway.BAD_OUTPUT_PASSES


def test_a_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    monkeypatch.delenv("GEMINI_API_KEY_FALLBACK")
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY is not set"):
        call_chain([M38], lambda m: "x", quiet)


# ---------------------------------------------------------------- the transparent cache

class Schema(BaseModel):
    a: int


class FakeReal:
    def __init__(self):
        self.calls = 0
        self.models = self
        self.files = "the real files api"

    def generate_content(self, *, model, contents, config=None, **kw):
        self.calls += 1
        return SimpleNamespace(text=json.dumps({"a": self.calls}), parsed=Schema(a=self.calls))


@pytest.fixture
def real(monkeypatch):
    fake = FakeReal()
    monkeypatch.setattr(gateway, "_real_client", lambda: fake)
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "1")
    return fake


def cfg(system="sys", schema=Schema):
    return SimpleNamespace(system_instruction=system, response_schema=schema, temperature=0, thinking_config=None)


def test_an_identical_request_is_answered_from_the_cache_without_calling_the_model(real):
    client = gateway.make_client()
    first = client.models.generate_content(model=M38, contents="the transcript", config=cfg())
    again = client.models.generate_content(model=M36, contents="the transcript", config=cfg())   # any model: same answer
    assert real.calls == 1
    assert again.parsed == first.parsed == Schema(a=1) and again.from_cache


def test_a_changed_prompt_or_content_is_a_different_request(real):
    client = gateway.make_client()
    client.models.generate_content(model=M38, contents="the transcript", config=cfg())
    client.models.generate_content(model=M38, contents="another transcript", config=cfg())
    client.models.generate_content(model=M38, contents="the transcript", config=cfg(system="a corrected prompt"))
    assert real.calls == 3


def test_an_answer_that_did_not_parse_is_never_stored(real, monkeypatch):
    monkeypatch.setattr(FakeReal, "generate_content",
                        lambda self, **kw: SimpleNamespace(text="garbage", parsed=None) if not setattr(self, "calls", self.calls + 1) else None)
    client = gateway.make_client()
    client.models.generate_content(model=M38, contents="x", config=cfg())
    client.models.generate_content(model=M38, contents="x", config=cfg())
    assert real.calls == 2


def test_contents_that_are_not_plain_text_are_never_cached(real):
    client = gateway.make_client()
    client.models.generate_content(model=M38, contents=["an uploaded file", "prompt"], config=cfg())
    client.models.generate_content(model=M38, contents=["an uploaded file", "prompt"], config=cfg())
    assert real.calls == 2


def test_the_cache_can_be_turned_off(real, monkeypatch):
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "0")
    client = gateway.make_client()
    client.models.generate_content(model=M38, contents="x", config=cfg())
    client.models.generate_content(model=M38, contents="x", config=cfg())
    assert real.calls == 2


def test_everything_else_is_the_real_clients(real):
    assert gateway.make_client().files == "the real files api"


def test_a_custom_model_list_never_hangs_when_it_is_closed_on_every_key(sleeps):
    # regression: the key used to be chosen from the BASE chain while openness was judged on the models passed in,
    # so a course with its own model list could loop for hours on a pair nobody was calling
    calls = []

    def attempt(m):
        calls.append(gateway.current_key())
        raise e429(85229)

    with pytest.raises(QuotaExhausted):
        call_chain(["a-course-specific-model"], attempt, quiet)
    assert calls == ["primary-key", "fallback-key"] and sleeps == []


def test_a_429_that_states_no_delay_does_not_spin(sleeps):
    calls = []

    def attempt(m):
        calls.append(m)
        if len(calls) < 5:
            raise RuntimeError("429 RESOURCE_EXHAUSTED and no retry delay stated")
        return "ok"

    assert call_chain([M38], attempt, quiet) == (M38, "ok")
    assert len(sleeps) == 4 and all(2 <= s <= 4 for s in sleeps)           # a pause between passes, never a hot loop


def test_time_the_computer_slept_is_not_an_outage_of_the_models(sleeps, monkeypatch):
    """A call that hangs while the laptop is asleep fails the moment it wakes (connection reset). That must not count as hours of an
    outage -- the run used to die with 'still unavailable after 3h' after a night's sleep instead of simply asking again."""
    clock = [0.0]
    monkeypatch.setattr(gateway.time, "monotonic", lambda: clock[0])
    calls = []

    def attempt(model):
        calls.append(model)
        if len(calls) == 1:
            clock[0] += 7 * 3600                        # the computer slept for seven hours during this call
            raise ConnectionError("[WinError 10054] An existing connection was forcibly closed by the remote host")
        return "ok"

    assert call_chain([M38], attempt, quiet) == (M38, "ok") and len(calls) == 2


def test_a_real_outage_is_still_given_up_after_the_deadline(sleeps, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(gateway.time, "monotonic", lambda: clock[0])

    def attempt(model):
        clock[0] += 600                                 # ten honest minutes per pass, every pass busy
        raise RuntimeError("503 UNAVAILABLE")

    with pytest.raises(RuntimeError, match="still unavailable after 3h"):
        call_chain([M38], attempt, quiet)
