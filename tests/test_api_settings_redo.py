"""A change of the API settings redoes the stages that store their result, the way a changed prompt does."""
import hashlib
from types import SimpleNamespace

from google.genai import types

from flashcards import audio_transcript, gateway, lesson_audio


def _use(monkeypatch, **settings):
    monkeypatch.setattr(gateway, "max_settings", lambda: {"thinking_config": types.ThinkingConfig(thinking_level=settings.get("level", types.ThinkingLevel.HIGH)),
                                                         "max_output_tokens": settings.get("tokens", 65_536)})


def _config(**kw):
    return types.GenerateContentConfig(system_instruction="s", **kw)


def test_the_transcript_fingerprint_follows_the_api_settings(monkeypatch):
    _use(monkeypatch)
    a = audio_transcript.transcript_fingerprint()
    assert a == audio_transcript.transcript_fingerprint()
    _use(monkeypatch, level=types.ThinkingLevel.MEDIUM)
    assert audio_transcript.transcript_fingerprint() != a
    _use(monkeypatch, tokens=32_000)
    assert audio_transcript.transcript_fingerprint() != a


def test_the_transcript_fingerprint_still_follows_the_prompt(monkeypatch):
    _use(monkeypatch)
    a = audio_transcript.transcript_fingerprint()
    monkeypatch.setattr(audio_transcript, "TRANSCRIBE_PROMPT", audio_transcript.TRANSCRIBE_PROMPT + " more")
    assert audio_transcript.transcript_fingerprint() != a


def test_a_transcript_made_under_other_settings_is_stale(monkeypatch):
    _use(monkeypatch)
    rec = SimpleNamespace(content_type="audio_transcript", transcript_text="t", transcript_fingerprint=audio_transcript.transcript_fingerprint())
    assert lesson_audio.is_current(rec)
    _use(monkeypatch, level=types.ThinkingLevel.LOW)
    assert not lesson_audio.is_current(rec)
    old = SimpleNamespace(content_type="audio_transcript", transcript_text="t",
                          transcript_fingerprint=hashlib.sha256(audio_transcript.TRANSCRIBE_PROMPT.encode("utf-8")).hexdigest()[:16])
    assert not lesson_audio.is_current(old)  # made before the settings were part of it


def test_the_ai_cache_key_follows_the_settings_but_not_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "1")
    high = gateway._cache_file("c", _config(**gateway.max_settings()))
    assert high == gateway._cache_file("c", _config(**gateway.max_settings(), http_options=types.HttpOptions(timeout=1_000)))
    medium = _config(thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM), max_output_tokens=65_536)
    assert gateway._cache_file("c", medium) != high
    fewer = _config(thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.HIGH), max_output_tokens=1_000)
    assert gateway._cache_file("c", fewer) != high


def test_the_signature_ignores_nothing_that_max_settings_sends(monkeypatch):
    _use(monkeypatch)
    a = gateway.settings_signature()
    _use(monkeypatch, tokens=1)
    assert gateway.settings_signature() != a
