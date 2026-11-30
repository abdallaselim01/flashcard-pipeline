from unittest.mock import patch

from flashcards.pipeline import _with_outer_retry, _OUTER_RETRY_DELAYS_SECONDS


def _log_collector():
    lines = []
    return lines, lines.append


def test_with_outer_retry_succeeds_immediately_without_retry():
    lines, log = _log_collector()
    with patch("flashcards.pipeline.time.sleep") as fake_sleep:
        result = _with_outer_retry(lambda: "OK", "desc", log)
    assert result == "OK"
    fake_sleep.assert_not_called()


def test_with_outer_retry_retries_then_succeeds():
    lines, log = _log_collector()
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("still down")
        return "RECOVERED"

    with patch("flashcards.pipeline.time.sleep") as fake_sleep:
        result = _with_outer_retry(flaky, "Fetch kept failing", log)

    assert result == "RECOVERED" and len(calls) == 3
    assert fake_sleep.call_args_list[0].args[0] == _OUTER_RETRY_DELAYS_SECONDS[0]
    assert any("Fetch kept failing" in l for l in lines)


def test_with_outer_retry_gives_up_after_exhausting_all_delays():
    lines, log = _log_collector()
    calls = []

    def always_fails():
        calls.append(1)
        raise RuntimeError("HTTP 429")

    with patch("flashcards.pipeline.time.sleep") as fake_sleep:
        try:
            _with_outer_retry(always_fails, "Fetch kept failing", log)
            assert False, "expected RuntimeError"
        except RuntimeError:
            pass

    assert len(calls) == 1 + len(_OUTER_RETRY_DELAYS_SECONDS)
    assert fake_sleep.call_count == len(_OUTER_RETRY_DELAYS_SECONDS)


def test_process_lesson_retries_a_failing_fetch_before_giving_up():
    """Regression test for the real incident: a YouTube 429 during fetch must be retried
    by the OUTER loop too, not just swallowed as an immediate pipeline failure."""
    import flashcards.pipeline as pipeline_mod

    attempts = []

    def flaky_fetch_transcript(url, lang_priority, log):
        attempts.append(1)
        if len(attempts) < 2:
            raise RuntimeError("yt-dlp failed: HTTP Error 429: Too Many Requests")
        class _T:
            title = "Lesson Title"
            raw_text = "some transcript text"
            video_id = "abc123"
        return _T()

    with patch.object(pipeline_mod, "fetch_transcript", side_effect=flaky_fetch_transcript), \
         patch.object(pipeline_mod.archive, "save_lesson"), \
         patch("flashcards.pipeline.time.sleep") as fake_sleep, \
         patch.object(pipeline_mod, "extract_items", side_effect=RuntimeError("stop after fetch for this test")):
        # example_captions is a captions-mode course; example_course now works from the audio (see below)
        result = pipeline_mod.process_lesson("https://www.youtube.com/watch?v=abc123", "example_captions", log=lambda *_: None)

    assert len(attempts) == 2  # failed once, retried, succeeded
    fake_sleep.assert_called_once()
    # the pipeline got PAST the fetch stage (it failed later, at the mocked extraction step)
    assert result.ok is False and "stop after fetch" in result.message


def _source(text="hello\nمرحبا"):
    from flashcards.lesson_audio import LessonSource
    return LessonSource(video_id="abc123", title="Lesson Title", upload_ts=None, transcript_text=text)


def test_english_course_works_from_the_audio_transcript_and_retries_a_failed_fetch():
    import flashcards.pipeline as pipeline_mod

    flaky = [RuntimeError("yt-dlp audio download failed: HTTP Error 429: Too Many Requests"), _source()]
    with patch.object(pipeline_mod.lesson_audio, "ensure_transcript", side_effect=flaky) as ensure, \
         patch.object(pipeline_mod, "fetch_transcript", side_effect=AssertionError("captions must not be used")), \
         patch("flashcards.pipeline.time.sleep"), \
         patch("flashcards.single_extract.extract_single", side_effect=RuntimeError("stop after fetch for this test")) as extract:
        result = pipeline_mod.process_lesson("https://www.youtube.com/watch?v=abc123", "example_course", log=lambda *_: None)

    assert ensure.call_count == 2                                   # failed once, retried, succeeded
    assert extract.call_args.args[2] == "hello\nمرحبا"                   # the english course extracts in one call, on the audio transcript
    assert result.ok is False and "stop after fetch" in result.message


def test_a_transcription_that_never_passes_fails_the_lesson_instead_of_falling_back_to_captions():
    import flashcards.pipeline as pipeline_mod
    from flashcards.audio_transcript import TranscriptionError

    with patch.object(pipeline_mod.lesson_audio, "ensure_transcript",
                      side_effect=TranscriptionError("no model produced an acceptable transcript")) as ensure, \
         patch.object(pipeline_mod, "fetch_transcript", side_effect=AssertionError("captions must not be used")), \
         patch("flashcards.pipeline.time.sleep"):
        result = pipeline_mod.process_lesson("https://www.youtube.com/watch?v=abc123", "example_course", log=lambda *_: None)

    assert ensure.call_count == 1 + len(_OUTER_RETRY_DELAYS_SECONDS)   # retried over the long backoff, then gave up
    assert result.ok is False and "Fetch failed after retries" in result.message


def test_replay_of_a_lesson_archived_from_captions_makes_a_fresh_audio_transcript():
    """Lessons archived before the switch hold garbled captions as their text; replaying one must
    not feed that to the pipeline, it must transcribe the (archived) audio."""
    import flashcards.pipeline as pipeline_mod
    from flashcards.archive import ArchivedLesson

    old = ArchivedLesson("example_course", "abc123", "https://youtu.be/abc123", "T", "captions", "garbled", None, "t")
    new = ArchivedLesson("example_course", "abc123", "https://youtu.be/abc123", "T", "audio_transcript", "clean", None, "t")
    with patch.object(pipeline_mod.archive, "get_lesson", side_effect=[old, new]), \
         patch.object(pipeline_mod.lesson_audio, "ensure_transcript", return_value=_source("clean")) as ensure, \
         patch.object(pipeline_mod, "_extract_and_push", return_value="done") as push:
        out = pipeline_mod.replay_lesson("abc123", "example_course", log=lambda *_: None)

    assert ensure.call_args.kwargs["force"] is True
    assert push.call_args.args[2] == "clean" and out == "done"


def test_replay_of_an_audio_transcript_lesson_reuses_the_saved_transcript_untouched():
    import flashcards.pipeline as pipeline_mod
    from flashcards.archive import ArchivedLesson

    rec = ArchivedLesson("example_course", "abc123", "https://youtu.be/abc123", "T", "audio_transcript", "clean", None, "t",
                         transcript_fingerprint=pipeline_mod.lesson_audio.transcript_fingerprint())   # made by the current prompt
    with patch.object(pipeline_mod.archive, "get_lesson", return_value=rec), \
         patch.object(pipeline_mod.lesson_audio, "ensure_transcript", side_effect=AssertionError("no re-transcription")), \
         patch.object(pipeline_mod, "_extract_and_push", return_value="done") as push:
        assert pipeline_mod.replay_lesson("abc123", "example_course", log=lambda *_: None) == "done"
    assert push.call_args.args[2] == "clean"