"""Daily-quota cool-downs and the primary/fallback API keys: a closed model is skipped until it reopens (capped),
the fallback key is used only while the primary's daily quota is closed for every model."""
from types import SimpleNamespace

import pytest

from flashcards import models
from flashcards.extractor import _call_with_retry

DAILY = ("429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'Quota exceeded ... model: MODEL\\n"
         "Please retry in 23h40m29.269179204s.', 'details': [{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier', "
         "'quotaDimensions': {'location': 'global', 'model': 'MODEL'}}, {'retryDelay': '85229s'}]}}")


def daily(model):
    return RuntimeError(DAILY.replace("MODEL", model))


M38, M36 = "gemini-3.8-flash", "gemini-3.6-flash"


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    monkeypatch.setenv("GEMINI_API_KEY_FALLBACK", "fallback-key")
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")


def test_a_daily_quota_429_takes_the_model_out_of_the_chain():
    assert models.get_chain() == [M38, M36]
    models.note_failure(daily(M38))
    assert models.get_chain() == [M36]
    assert models.active_key() == "primary-key"          # one model is still open on the primary


def test_the_closure_lasts_exactly_as_long_as_the_server_says_with_no_cap(monkeypatch):
    now = 1_000_000.0
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now))
    models.note_failure(daily(M38))                                     # the server says 85229 s (23h40m)
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now + 85229 - 1))
    assert models.get_chain() == [M36]
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now + 85229 + 1))
    assert models.get_chain() == [M38, M36]


def test_the_stated_delay_decides_not_the_name_of_the_quota(monkeypatch):
    # the very same per-day quota has been answered with "retry in 30s": only the delay says how long
    now = 1_000_000.0
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now))
    models.note_failure(daily(M38).__class__(DAILY.replace("MODEL", M38).replace("85229s", "30s")))
    assert models.get_chain() == [M36]
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now + 31))
    assert models.get_chain() == [M38, M36]


def test_a_per_minute_429_closes_the_model_for_its_short_delay(monkeypatch):
    now = 1_000_000.0
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now))
    models.note_failure(RuntimeError("429 RESOURCE_EXHAUSTED 'model': 'gemini-3.8-flash' quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier retryDelay: '16s'"))
    assert models.get_chain() == [M36]
    monkeypatch.setattr(models, "time", SimpleNamespace(time=lambda: now + 17))
    assert models.get_chain() == [M38, M36]


def test_the_structured_retry_info_is_read_before_the_text():
    class ApiError(Exception):
        code = 429
        details = {"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "42s"}]}}
    assert models.retry_after_seconds(ApiError("429 RESOURCE_EXHAUSTED retryDelay: '5s'")) == 42.0
    assert models.retry_after_seconds(RuntimeError("429 ... Please retry in 1h2m3s.")) == 3723.0
    assert models.retry_after_seconds(RuntimeError("429 with no delay at all")) is None


def test_only_a_429_with_a_stated_delay_and_a_model_opens_a_cooldown():
    models.note_failure(RuntimeError("503 UNAVAILABLE. high demand 'model': 'gemini-3.8-flash'"))
    models.note_failure(RuntimeError("429 but no model and no delay PerDay"))
    models.note_failure(RuntimeError("429 RESOURCE_EXHAUSTED 'model': 'gemini-3.8-flash' and no delay stated"))
    assert models.get_chain() == [M38, M36] and models.active_key() == "primary-key"


def test_seconds_until_open_is_zero_while_any_pair_is_open():
    assert models.seconds_until_open([M38, M36]) == 0
    models.note_failure(daily(M38))
    assert models.seconds_until_open([M38, M36]) == 0                    # M36 is still open on the primary
    models.note_failure(daily(M36))
    assert models.seconds_until_open([M38, M36]) == 0                    # the fallback key is untouched
    models.note_failure(daily(M38)); models.note_failure(daily(M36))     # now recorded for the fallback too
    assert 85000 < models.seconds_until_open([M38, M36]) <= 85229


def test_the_fallback_key_is_used_only_when_the_primary_is_closed_for_every_model():
    models.note_failure(daily(M38))
    assert models.active_key() == "primary-key"
    models.note_failure(daily(M36))                                     # recorded for the primary (active at that moment)
    assert models.active_key() == "fallback-key"
    assert models.get_chain() == [M38, M36]                             # the fallback's quota is untouched
    assert models.has_open_key()


def test_when_every_key_is_closed_the_primary_is_probed_again_and_all_models_are_tried():
    for m in (M38, M36):
        models.note_failure(daily(m))
    models.note_failure(daily(M38))                                     # now recorded for the fallback
    models.note_failure(daily(M36))
    assert not models.has_open_key()
    assert models.active_key() == "primary-key"
    assert models.get_chain() == [M38, M36]                             # never empty


def test_a_cooldown_belongs_to_the_key_that_earned_it(monkeypatch):
    models.note_failure(daily(M38))
    monkeypatch.setenv("GEMINI_API_KEY", "some-other-project")
    monkeypatch.delenv("GEMINI_API_KEY_FALLBACK")
    assert models.get_chain() == [M38, M36]
    monkeypatch.setenv("GEMINI_API_KEY", "primary-key")
    assert models.get_chain() == [M36]


def test_without_a_fallback_the_primary_is_always_the_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY_FALLBACK")
    for m in (M38, M36):
        models.note_failure(daily(m))
    assert models.active_key() == "primary-key" and not models.has_open_key()


def test_every_model_call_records_the_cooldown_through_call_with_retry():
    def closed():
        raise daily(M38)

    with pytest.raises(RuntimeError):
        _call_with_retry(closed, log=lambda *_: None)
    assert models.get_chain() == [M36]