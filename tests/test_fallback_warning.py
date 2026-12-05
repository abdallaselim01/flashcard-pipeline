"""The FALLBACK warning compares with the CONFIGURED first model, so it still fires when that model's daily quota is closed
(get_chain() drops a closed model: using it to find the primary made the fallback look like the primary)."""
from types import SimpleNamespace

import pytest

from flashcards import models
from flashcards.pipeline import _log_model_used

M38, M36 = "gemini-3.8-flash", "gemini-3.6-flash"
DAILY = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'Quota exceeded ... model: MODEL\\n"
         "Please retry in 19h55m44s.', 'details': [{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier', "
         "'quotaDimensions': {'location': 'global', 'model': 'MODEL'}}, {'retryDelay': '71744s'}]}}")
COURSE = SimpleNamespace(gemini_models=())


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.delenv("GEMINI_API_KEY_FALLBACK", raising=False)
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")


def run(model_used):
    lines = []
    _log_model_used(SimpleNamespace(model_used=model_used), COURSE, lines.append)
    return lines


def test_the_fallback_is_warned_about_while_the_primary_is_closed_for_the_day():
    models.note_failure(RuntimeError(DAILY.replace("MODEL", M38)))
    assert models.get_chain() == [M36]                                   # the open chain now starts with the fallback
    lines = run(M36)
    assert lines[0] == f"  Model used: {M36}"
    assert any("FALLBACK" in l and M38 in l for l in lines[1:]), lines


def test_the_fallback_is_warned_about_while_the_primary_is_open():
    lines = run(M36)
    assert any("FALLBACK" in l and M38 in l for l in lines[1:]), lines


def test_the_primary_gets_no_warning_even_when_it_was_closed_later():
    assert run(M38) == [f"  Model used: {M38}"]
    models.note_failure(RuntimeError(DAILY.replace("MODEL", M38)))
    assert run(M38) == [f"  Model used: {M38}"]                          # e.g. a stored answer of the primary
