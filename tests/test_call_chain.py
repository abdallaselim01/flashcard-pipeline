"""call_chain: THE model-chain primitive (the gateway's) -- each open model once per pass, straight on to the next."""
import pytest

from flashcards import gateway, models
from flashcards.extractor import call_chain   # re-exported: the same function as gateway.call_chain


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_API_KEY_FALLBACK", "fallback-key")
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")
    monkeypatch.setattr(gateway.time, "sleep", lambda s: None)


def test_it_is_the_gateways_function():
    assert call_chain is gateway.call_chain


def test_first_success_wins_and_a_failure_moves_straight_on():
    seen = []

    def attempt(m):
        seen.append(m)
        if m == "a":
            raise RuntimeError("503 UNAVAILABLE")
        return f"answer-{m}"

    assert call_chain(["a", "b", "c"], attempt, log=lambda *_: None) == ("b", "answer-b")
    assert seen == ["a", "b"]          # one attempt each, no retry on "a", "c" never touched


def test_when_every_model_keeps_answering_unusably_it_raises():
    def attempt(m):
        raise ValueError("not json")

    with pytest.raises(RuntimeError, match="All models in fallback chain failed"):
        call_chain(["a", "b"], attempt, log=lambda *_: None)


def test_a_quota_429_opens_a_cooldown_for_the_model():
    err = ("429 RESOURCE_EXHAUSTED ... GenerateRequestsPerDayPerProjectPerModel-FreeTier 'model': 'gemini-3.8-flash' ... 'retryDelay': '85229s'")

    def attempt(m):
        raise RuntimeError(err)

    with pytest.raises(gateway.QuotaExhausted):
        call_chain(["gemini-3.8-flash"], attempt, log=lambda *_: None)
    assert models.get_chain() == ["gemini-3.6-flash"]
