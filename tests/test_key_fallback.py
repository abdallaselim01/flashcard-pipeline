"""The outer retry switches to the fallback key at once (no wait) when the primary's daily quota is closed,
and stops only when no key has quota left."""
import pytest

from flashcards import models, pipeline

DAILY = ("429 RESOURCE_EXHAUSTED ... GenerateRequestsPerDayPerProjectPerModel-FreeTier 'model': '{m}' ... 'retryDelay': '85229s'")


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_API_KEY_FALLBACK", "fallback-key")
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: pytest.fail(f"must not wait ({s}s) on a key switch"))


class _Log:
    def __init__(self):
        self.lines = []

    def __call__(self, msg="", *a, **k):
        self.lines.append(str(msg))


def test_a_closed_primary_switches_to_the_fallback_without_waiting():
    seen = []

    def stage():
        seen.append(models.active_key())
        if models.active_key() == "primary-key":
            for m in ("gemini-3.8-flash", "gemini-3.6-flash"):
                models.note_failure(RuntimeError(DAILY.format(m=m)))
            raise RuntimeError("All models in fallback chain failed. Last error: " + DAILY.format(m="gemini-3.6-flash"))
        return "ok"

    log = _Log()
    assert pipeline._with_outer_retry(stage, "x", log) == "ok"
    assert seen == ["primary-key", "fallback-key"]
    assert any("fallback key" in l for l in log.lines)


def test_when_every_key_is_closed_it_stops_instead_of_waiting():
    def stage():
        for m in ("gemini-3.8-flash", "gemini-3.6-flash"):
            models.note_failure(RuntimeError(DAILY.format(m=m)))
        raise RuntimeError("All models in fallback chain failed. Last error: " + DAILY.format(m="gemini-3.6-flash"))

    log = _Log()
    with pytest.raises(RuntimeError):
        pipeline._with_outer_retry(stage, "x", log)
    assert any("every key" in l for l in log.lines)