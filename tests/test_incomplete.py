"""Incomplete lessons: a lesson that ends with taught words still without a card is marked, retried by the listener by itself, and
forgotten once it is complete (or its course is wiped). No model, no Anki, no network."""
import dataclasses
import os
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from flashcards import completion, incomplete, listener, models, notify, pipeline, status, wipe
from flashcards.courses import get_course

NOW = 1_800_000_000.0


# ---------------------------------------------------------------- the store

def test_the_pauses_grow_and_the_lesson_is_given_up_after_the_last_one():
    rec = incomplete.mark("c", "v", "T", ["shelf"], now=NOW)
    assert rec["state"] == "pending" and rec["next_try"] == NOW + 10 * 60 and rec["attempts"] == 0
    seen = [10]
    for n in range(1, 5):
        incomplete.note_retry("c", "v", now=NOW)
        rec = incomplete.mark("c", "v", "T", ["shelf"], now=NOW)          # the retry ended incomplete again
        if n < 4:
            seen.append(round((rec["next_try"] - NOW) / 60))
    assert seen == [10, 30, 90, 240]
    assert rec["state"] == "gave_up" and rec["next_try"] is None and rec["attempts"] == 4
    assert incomplete.due(NOW + 10**7) == []                               # a lesson given up is never due


def test_a_retry_that_dies_before_it_can_report_is_still_scheduled_again():
    incomplete.mark("c", "v", "T", ["shelf"], now=NOW)
    rec = incomplete.note_retry("c", "v", now=NOW + 700)
    assert rec["attempts"] == 1 and rec["next_try"] == NOW + 700 + 10 * 60  # the safety net


def test_only_a_pending_marker_whose_time_has_come_is_due():
    incomplete.mark("c", "a", "A", [], now=NOW)
    incomplete.mark("c", "b", "B", [], now=NOW + 3600)
    assert [r["video_id"] for r in incomplete.due(NOW + 11 * 60)] == ["a"]
    incomplete.stop("c", "a", "quota closed")
    assert incomplete.due(NOW + 11 * 60) == [] and incomplete.load("c", "a")["state"] == "stopped"


def test_clear_and_clear_course():
    incomplete.mark("c", "a", "A", [], now=NOW)
    incomplete.mark("c", "b", "B", [], now=NOW)
    incomplete.mark("d", "x", "X", [], now=NOW)
    assert incomplete.clear("c", "a") and not incomplete.clear("c", "a")
    assert incomplete.clear_course("c") == 1
    assert [r["video_id"] for r in incomplete.all_markers()] == ["x"]


# ---------------------------------------------------------------- the pipeline marks and clears

class _Log:
    def __call__(self, msg="", *a, **k):
        pass

    def stage_done(self, *a, **k):
        pass

    def exception(self, *a, **k):
        pass

    def close(self, msg):
        pass


def _run(report, recall_result=None, video_id="VID1"):
    """One run of the sectioned course through _extract_and_push, every model/Anki stage stubbed; `report` is what the completion pass
    returns, `recall_result` what the post-push recall check returns (only used when the pass did not review the cards)."""
    course = get_course("example_course")
    assert course.sectioned and course.input_mode == "audio_transcript"
    item = SimpleNamespace(term="x", category="vocabulary", meaning="m", compare=[])
    outcome = SimpleNamespace(items=[item], story_text="", rules=[], model_used="fake", skipped_unverified=[], recall_done=False)

    def complete(course, outcome, transcript, log=print, models=None):
        outcome.recall_done = report.recall_ran
        return report

    recall = SimpleNamespace(check_recall=lambda *a, **k: recall_result or SimpleNamespace(summary=lambda: "ok", missed=[], error=None))
    with ExitStack() as st:
        st.enter_context(patch("flashcards.single_extract.extract_single", lambda *a, **k: outcome))
        st.enter_context(patch.object(completion, "complete_outcome", complete))
        for name in ("check_arabic", "sync_lesson_tags"):
            st.enter_context(patch.object(pipeline, name, lambda *a, **k: None))
        st.enter_context(patch.object(pipeline, "plan_note_additions", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "commit_note_additions", lambda *a, **k: None))
        st.enter_context(patch.object(pipeline, "check_formatting", lambda *a, **k: ([], None)))
        st.enter_context(patch.object(pipeline, "review", SimpleNamespace(maybe_generate_cycle_review=lambda *a, **k: None)))
        st.enter_context(patch.object(pipeline, "recall", recall))
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: None))
        st.enter_context(patch.object(pipeline, "push_new_items", lambda *a, **k: (1, 0)))
        st.enter_context(patch.object(pipeline, "sync", lambda: True))
        return pipeline._extract_and_push(course, "Lesson", "some transcript", None, _Log(), video_id=video_id)


def _rep(error=None, missing=(), recall_ran=True):
    r = completion.CompletionReport(missing=list(missing), error=error)
    r.recall_ran = recall_ran
    return r


def test_a_run_whose_completion_pass_could_not_finish_is_reported_incomplete_and_marked():
    result = _run(_rep(error="503 UNAVAILABLE", missing=["shelf", "swipe"]))
    assert result.ok and result.incomplete and result.missing_words == ["shelf", "swipe"]
    assert "INCOMPLETE (shelf, swipe)" in result.message and "retried automatically" in result.message
    marker = incomplete.load("example_course", "VID1")
    assert marker["words"] == ["shelf", "swipe"] and marker["state"] == "pending"


def test_a_complete_run_removes_the_marker():
    incomplete.mark("example_course", "VID1", "Lesson", ["shelf"], now=NOW)
    result = _run(_rep())
    assert result.ok and not result.incomplete and "INCOMPLETE" not in result.message
    assert incomplete.load("example_course", "VID1") is None


def test_when_the_review_could_not_run_before_the_push_the_post_push_check_decides():
    # the pass could not even review the cards (recall_ran False) -> the check after the push is the verdict
    still_failing = SimpleNamespace(summary=lambda: "skipped", missed=[], error="503")
    assert _run(_rep(error="503", recall_ran=False), still_failing).incomplete                       # still cannot run: unchecked
    found = SimpleNamespace(summary=lambda: "gap", missed=[("shelf", "taught")], error=None)
    result = _run(_rep(error="503", recall_ran=False), found)
    assert result.incomplete and result.missing_words == ["shelf"]
    clean = SimpleNamespace(summary=lambda: "ok", missed=[], error=None)
    result = _run(_rep(error="503", recall_ran=False), clean)
    assert not result.incomplete and incomplete.load("example_course", "VID1") is None                # recovered by itself


def test_automatic_retries_used_up_say_so():
    incomplete.mark("example_course", "VID1", "L", [])
    for _ in incomplete.RETRY_DELAYS_MINUTES:
        incomplete.note_retry("example_course", "VID1")
    result = _run(_rep(error="503", missing=["shelf"]))
    assert result.incomplete and "automatic retries are used up" in result.message


# ---------------------------------------------------------------- the listener retries

@pytest.fixture
def toasts(monkeypatch):
    sent = []
    monkeypatch.setattr(listener, "send_toast", lambda title, message, ok, log: sent.append((title, ok)))
    monkeypatch.setattr(listener, "_ev", lambda *a, **k: None)
    return sent


def test_a_due_lesson_is_replayed_once_the_listener_is_idle(toasts):
    incomplete.mark("example_course", "VID1", "Lesson", ["shelf"], now=NOW)
    queued = []
    n = listener._retry_due_lessons(NOW + 11 * 60, enqueue=lambda url, course: queued.append((url, course)) or ("queued", 1))
    assert n == 1 and queued == [("https://www.youtube.com/watch?v=VID1", "example_course")]
    assert incomplete.load("example_course", "VID1")["attempts"] == 1
    assert listener._retry_due_lessons(NOW + 11 * 60, enqueue=lambda *a: queued.append(a) or ("queued", 1)) == 0   # not due again yet


def test_nothing_is_retried_while_a_lesson_runs_or_before_its_time(toasts, monkeypatch):
    incomplete.mark("example_course", "VID1", "Lesson", ["shelf"], now=NOW)
    assert listener._retry_due_lessons(NOW + 60, enqueue=lambda *a: pytest.fail("too early")) == 0
    monkeypatch.setattr(listener, "_active_runs", 1)
    assert listener._retry_due_lessons(NOW + 3600, enqueue=lambda *a: pytest.fail("a lesson is running")) == 0


def test_a_closed_quota_parks_the_lesson_instead_of_asking_again(toasts, monkeypatch):
    incomplete.mark("example_course", "VID1", "Lesson", ["shelf"], now=NOW)
    monkeypatch.setattr(models, "seconds_until_open", lambda chain: 7200)
    assert listener._retry_due_lessons(NOW + 3600, enqueue=lambda *a: pytest.fail("quota is closed")) == 0
    assert incomplete.load("example_course", "VID1")["state"] == "stopped"
    assert toasts and toasts[0][1] is False and "incomplete" in toasts[0][0]


# ---------------------------------------------------------------- status, wipe, notify

def test_status_lists_incomplete_lessons():
    course = get_course("example_course")
    rec = incomplete.mark("example_course", "VID1", "Lesson", ["shelf", "swipe"], now=NOW)
    text = status.render(course, [], "open", True, [rec])
    assert "Incomplete lessons" in text and "VID1: shelf, swipe" in text and "next automatic retry" in text
    assert "Incomplete" not in status.render(course, [], "open", True)


def test_a_wipe_clears_the_courses_markers_and_recycles_its_snapshots(tmp_path):
    course = get_course("example_course")
    incomplete.mark("example_course", "VID1", "L", [], now=NOW)
    incomplete.mark("example_audio", "VID2", "L", [], now=NOW)
    (wipe.SNAPSHOT_DIR / "example_course").mkdir(parents=True)
    recycled = []
    with patch.object(wipe, "_invoke", lambda action, **p: [] if action in ("findNotes", "getMediaFilesNames") else None), \
            patch.object(wipe, "backup_collection", lambda **k: None), patch.object(wipe, "BACKUPS_ROOT", tmp_path), \
            patch.object(wipe, "recycle", recycled.append):
        wipe.wipe_course(course, log=lambda *_: None)
    assert incomplete.load("example_course", "VID1") is None and incomplete.load("example_audio", "VID2") is not None
    assert recycled == [wipe.SNAPSHOT_DIR / "example_course"]


@pytest.mark.skipif(os.name != "nt", reason="the toast helper is Windows-only")
def test_a_toast_leaves_nothing_behind_in_temp():
    seen = []

    def fake_run(args, **kwargs):
        seen.append(os.path.dirname(args[-1]))
        assert os.path.isdir(seen[0])                                  # the helper files exist while PowerShell reads them
        return SimpleNamespace(returncode=0)

    with patch.object(notify.subprocess, "run", fake_run):
        notify.send_toast("t", "m")
    assert seen and not os.path.exists(seen[0])