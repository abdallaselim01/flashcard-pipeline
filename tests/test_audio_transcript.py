"""The audio-transcript stage: the deterministic quality gate and the model-fallback behaviour.

A transcript made from the lesson audio replaces YouTube's captions as the pipeline's source of
truth, so a truncated, padded, sparse or empty result must be REJECTED rather than used, and a
transcript failure must surface as a failure -- never as a silent fallback to a weaker source.
"""
import pytest

from flashcards import audio_transcript as at
from flashcards.audio_transcript import TimedLine, check_transcript, parse_timed


@pytest.fixture(autouse=True)
def _fresh_breaker():
    at._cooldown_until.clear()  # module-level circuit-breaker state must not leak between tests
    at._empty_streak.clear()
    yield
    at._cooldown_until.clear()
    at._empty_streak.clear()


def _good(duration=1200, step=10, words_per_line=11):
    """A plausible transcript: a line every `step` seconds covering the whole lesson."""
    return [TimedLine(s, " ".join(["word"] * words_per_line)) for s in range(0, duration, step)]


# ---------------------------------------------------------------- parsing

def test_parse_reads_minutes_seconds_and_hours():
    lines, untimed = parse_timed("[00:06] Hello everyone.\n[1:02:03] late line\n[12:30] mid line")
    assert [(l.seconds, l.text) for l in lines] == [(6, "Hello everyone."), (3723, "late line"), (750, "mid line")]
    assert untimed == 0


def test_parse_joins_an_untimed_continuation_to_the_previous_line_and_counts_it():
    lines, untimed = parse_timed("[00:06] He said\nsomething long\n[00:09] Next")
    assert [(l.seconds, l.text) for l in lines] == [(6, "He said something long"), (9, "Next")]
    assert untimed == 1


def test_parse_ignores_code_fences_and_blank_lines():
    lines, _ = parse_timed("```text\n\n[00:01] a b c\n```\n")
    assert [l.text for l in lines] == ["a b c"]


# ---------------------------------------------------------------- the quality gate

def test_a_complete_transcript_passes():
    assert check_transcript(_good(), 0, 1200) == []


def test_an_empty_transcript_is_rejected():
    assert check_transcript([], 0, 1200) == ["empty transcript"]


def test_a_truncated_transcript_is_rejected():
    problems = check_transcript(_good(duration=600), 0, 1200)  # stops halfway through the lesson
    assert any("truncated" in p for p in problems)


def test_lines_past_the_end_of_the_lesson_are_rejected_as_invented():
    lines = _good() + [TimedLine(1500, "invented tail " * 3)]
    assert any("past the end" in p for p in check_transcript(lines, 0, 1200))


def test_a_long_silent_stretch_is_rejected():
    lines = [l for l in _good() if not 300 <= l.seconds < 520]  # a ~3.5 minute hole
    assert any("gap" in p for p in check_transcript(lines, 0, 1200))


def test_implausible_speech_density_is_rejected_in_both_directions():
    assert any("words/second" in p for p in check_transcript(_good(words_per_line=1, step=30), 0, 1200))   # sparse
    assert any("words/second" in p for p in check_transcript(_good(words_per_line=80, step=5), 0, 1200))   # padded


def test_timestamps_going_backwards_are_rejected():
    lines = _good()
    for i in range(0, len(lines) - 1, 4):  # scramble many neighbours
        lines[i], lines[i + 1] = lines[i + 1], TimedLine(lines[i].seconds - 60, lines[i + 1].text)
    assert any("backwards" in p for p in check_transcript(lines, 0, 1200))


def test_many_untimed_lines_are_rejected():
    assert any("without a timestamp" in p for p in check_transcript(_good(), 40, 1200))


def test_without_a_known_duration_only_the_duration_free_checks_apply():
    assert check_transcript(_good(), 0, None) == []
    assert check_transcript([], 0, None) == ["empty transcript"]


# ---------------------------------------------------------------- model fallback

class _Files:
    def delete(self, name):
        pass


class _Client:
    files = _Files()


def _run(monkeypatch, outputs, duration=1200):
    """transcribe_audio with the Gemini plumbing replaced: `outputs` maps model -> raw text or an
    Exception to raise."""
    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(at.genai, "Client", lambda api_key: _Client())
    monkeypatch.setattr(at, "_upload_and_wait", lambda client, path, log=print: type("F", (), {"name": "f"})())

    def fake_generate(client, model, audio_file, title, log):
        calls.append(model)
        out = outputs[model]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(at, "_generate", fake_generate)
    result = at.transcribe_audio("x.mp3", duration=duration, models=list(outputs), log=lambda *_: None)
    return result, calls


def _raw(lines):
    return "\n".join(f"[{l.seconds // 60:02d}:{l.seconds % 60:02d}] {l.text}" for l in lines)


def test_a_rejected_transcript_falls_through_to_the_next_model_and_the_good_one_is_used(monkeypatch):
    outputs = {"m1": _raw(_good(duration=300)), "m2": RuntimeError("503 UNAVAILABLE"), "m3": _raw(_good())}
    result, calls = _run(monkeypatch, outputs)
    assert calls == ["m1", "m2", "m3"]
    assert result.model == "m3" and len(result.lines) == 120
    assert result.timed.startswith("[00:00] ") and "[" not in result.text


def test_the_first_acceptable_transcript_stops_the_chain(monkeypatch):
    outputs = {"m1": _raw(_good()), "m2": _raw(_good())}
    _, calls = _run(monkeypatch, outputs)
    assert calls == ["m1"]


def test_when_no_model_gives_an_acceptable_transcript_it_fails_loudly_with_every_reason(monkeypatch):
    outputs = {"m1": RuntimeError("empty response (finish_reason=MALFORMED_RESPONSE)"), "m2": _raw(_good(duration=300))}
    with pytest.raises(at.TranscriptionError) as e:
        _run(monkeypatch, outputs)
    msg = str(e.value)
    assert "m1: empty response" in msg and "m2: rejected" in msg and "truncated" in msg


# ---------------------------------------------------------------- circuit breaker

def test_a_model_that_just_failed_as_unavailable_is_skipped_for_the_next_lesson(monkeypatch):
    outputs = {"m1": RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand."),
               "m2": _raw(_good())}
    _, first_calls = _run(monkeypatch, outputs)
    assert first_calls == ["m1", "m2"]          # m1 costs one failed attempt, m2 succeeds

    outputs["m1"] = _raw(_good())               # even if m1 would work now, it is cooling down
    result, second_calls = _run(monkeypatch, outputs)
    assert second_calls == ["m2"] and result.model == "m2"


def test_a_rejected_transcript_is_not_an_outage_and_does_not_cool_the_model_down(monkeypatch):
    outputs = {"m1": _raw(_good(duration=300)), "m2": _raw(_good())}   # m1 answers, but truncated
    _run(monkeypatch, outputs)
    assert at._cooldown_until == {}


def test_a_model_that_returns_nothing_on_consecutive_lessons_is_cooled_down(monkeypatch):
    outputs = {"m1": RuntimeError("empty response (finish_reason=STOP)"), "m2": _raw(_good())}
    _, first = _run(monkeypatch, outputs)
    _, second = _run(monkeypatch, outputs)
    assert first == ["m1", "m2"] and second == ["m1", "m2"]   # one empty answer is not yet an outage
    outputs["m1"] = _raw(_good())
    result, third = _run(monkeypatch, outputs)
    assert third == ["m2"] and result.model == "m2"           # two in a row opened the cooldown


def test_an_empty_answer_between_successes_does_not_cool_a_healthy_model_down(monkeypatch):
    bad = RuntimeError("empty response (finish_reason=STOP)")
    outputs = {"m1": bad, "m2": _raw(_good())}
    _run(monkeypatch, outputs)                                # empty once
    outputs["m1"] = _raw(_good())
    _, worked = _run(monkeypatch, outputs)
    assert worked == ["m1"]                                   # it answered: the streak is reset
    outputs["m1"] = bad
    _run(monkeypatch, outputs)                                # empty once more -- not two in a row
    outputs["m1"] = _raw(_good())
    _, calls = _run(monkeypatch, outputs)
    assert calls == ["m1"]


def test_when_every_model_is_cooling_down_they_are_all_still_tried(monkeypatch):
    outputs = {"m1": RuntimeError("503 UNAVAILABLE"), "m2": RuntimeError("503 UNAVAILABLE")}
    with pytest.raises(at.TranscriptionError):
        _run(monkeypatch, outputs)
    outputs = {"m1": _raw(_good()), "m2": _raw(_good())}               # both recovered, both in cooldown
    result, calls = _run(monkeypatch, outputs)
    assert calls == ["m1"] and result.model == "m1"                    # soonest-to-recover first, never given up on