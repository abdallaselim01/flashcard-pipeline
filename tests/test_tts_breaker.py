"""The TTS refusal breaker: a service that refuses requests is left alone for a while; a network blip still retries."""
import pytest

from flashcards import tts


class Refused(Exception):
    def __init__(self, status=403):
        super().__init__(f"{status}, message='Invalid response status'")
        self.status = status


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    tts._refused_until = 0.0
    monkeypatch.setattr(tts.time, "sleep", lambda s: None)   # no real waiting in tests
    yield
    tts._refused_until = 0.0


def _install(monkeypatch, behaviours):
    calls = []

    async def fake(text, voice, out_path):
        calls.append(text)
        outcome = behaviours[min(len(calls), len(behaviours)) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        out_path.write_bytes(b"mp3")

    monkeypatch.setattr(tts, "_synthesize", fake)
    return calls


def test_a_refusal_is_not_retried_and_pauses_synthesis(monkeypatch):
    calls = _install(monkeypatch, [Refused(403)])
    assert tts.generate_audio("tea", "en-US-AriaNeural", "c", log=lambda m: None) is None
    assert len(calls) == 1                                   # no 2s/5s retries against a service that said no
    assert tts.generate_audio("coffee", "en-US-AriaNeural", "c", log=lambda m: None) is None
    assert len(calls) == 1                                   # and the next card does not even ask


def test_synthesis_resumes_when_the_pause_is_over(monkeypatch):
    calls = _install(monkeypatch, [Refused(403), "ok"])
    tts.generate_audio("tea", "en-US-AriaNeural", "c", log=lambda m: None)
    tts._refused_until = 0.0                                 # the cooldown has elapsed
    assert tts.generate_audio("coffee", "en-US-AriaNeural", "c", log=lambda m: None) is not None
    assert len(calls) == 2


def test_rate_limiting_is_a_refusal_too(monkeypatch):
    calls = _install(monkeypatch, [Refused(429)])
    tts.generate_audio("tea", "en-US-AriaNeural", "c", log=lambda m: None)
    tts.generate_audio("coffee", "en-US-AriaNeural", "c", log=lambda m: None)
    assert len(calls) == 1


def test_a_network_blip_still_retries_and_never_pauses(monkeypatch):
    calls = _install(monkeypatch, [ConnectionError("blip"), ConnectionError("blip"), "ok"])
    assert tts.generate_audio("tea", "en-US-AriaNeural", "c", log=lambda m: None) is not None
    assert len(calls) == 3                                   # first try + the two retries
    assert tts._refused_until == 0.0


def test_a_course_without_a_voice_never_calls_the_service(monkeypatch):
    calls = _install(monkeypatch, ["ok"])
    assert tts.generate_audio("tea", "", "c", log=lambda m: None) is None
    assert calls == []
