"""One definition of "the daily quota is used up", and the production stage (writing correction / voice note) going through the gateway."""
from types import SimpleNamespace

import pytest

from flashcards import gateway, pipeline, production


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(gateway.time, "sleep", lambda s: None)


def test_the_typed_gateway_error_counts_as_a_closed_daily_quota():
    assert pipeline._is_daily_quota_exhausted(gateway.QuotaExhausted(1.0, "QUOTA_EXHAUSTED: every model is closed")) is True


def test_a_raw_per_day_429_and_the_gateways_text_inside_another_error_count_too():
    assert pipeline._is_daily_quota_exhausted(RuntimeError("429 ... GenerateRequestsPerDayPerProjectPerModel-FreeTier ...")) is True
    assert pipeline._is_daily_quota_exhausted(RuntimeError("stage failed: QUOTA_EXHAUSTED: every model is closed until 10:00")) is True


def test_an_outage_is_not_a_quota():
    assert pipeline._is_daily_quota_exhausted(RuntimeError("503 UNAVAILABLE. high demand")) is False
    assert pipeline._is_daily_quota_exhausted(RuntimeError("429 ... GenerateRequestsPerMinutePerProjectPerModel ...")) is False


def test_quota_exhausted_stops_the_outer_retry_at_once(monkeypatch):
    """No 3/6/12 minute waits (and no run lock held for 21 minutes) for an error that waiting cannot fix."""
    monkeypatch.setattr(pipeline, "has_open_key", lambda: False)
    waits = []
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: waits.append(s))

    def stage():
        raise gateway.QuotaExhausted(1.0, "QUOTA_EXHAUSTED: every model is closed on every key")

    with pytest.raises(gateway.QuotaExhausted):
        pipeline._with_outer_retry(stage, "fetch", lambda *_: None)
    assert waits == []


def _fake_client(behaviour):
    return SimpleNamespace(models=SimpleNamespace(generate_content=behaviour))


def test_production_call_returns_the_parsed_answer_through_the_gateway(monkeypatch):
    parsed = object()
    monkeypatch.setattr(production, "make_client", lambda: _fake_client(lambda **kw: SimpleNamespace(parsed=parsed)))
    out = production._run_schema_call(SimpleNamespace(gemini_models=()), "system", "text", object, log=lambda *_: None)
    assert out is parsed


def test_production_call_on_a_closed_quota_raises_the_typed_error_not_a_generic_one(monkeypatch):
    err = "429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel-FreeTier 'retryDelay': '85229s'"

    def boom(**kw):
        raise RuntimeError(err)

    monkeypatch.setattr(production, "make_client", lambda: _fake_client(boom))
    with pytest.raises(gateway.QuotaExhausted):
        production._run_schema_call(SimpleNamespace(gemini_models=()), "system", "text", object, log=lambda *_: None)


def test_production_call_builds_a_file_prompt_inside_each_attempt(monkeypatch):
    built = []

    def contents(client):
        built.append(client)
        return ["uploaded-file", "words"]

    seen = {}

    def ok(**kw):
        seen["contents"] = kw["contents"]
        return SimpleNamespace(parsed="done")

    client = _fake_client(ok)
    monkeypatch.setattr(production, "make_client", lambda: client)
    assert production._run_schema_call(SimpleNamespace(gemini_models=()), "system", contents, object, log=lambda *_: None) == "done"
    assert built == [client] and seen["contents"] == ["uploaded-file", "words"]
