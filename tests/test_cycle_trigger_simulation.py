"""Simulation of the automatic path at the last lesson of a cycle (archive.CYCLE_SIZE) -- through the REAL pipeline function.

Drives pipeline._extract_and_push for lessons 1..CYCLE_SIZE of a cycle (extraction and the Anki/Gemini pushes are
stubbed; the review module, its sheet builder, the lesson-position logic and review_state run for
real against an in-memory Anki). Checks that:
  * nothing happens before the cycle's last lesson;
  * the last lesson builds the cycle's review sheet, records the cycle as completed, and sends NO notification;
  * the reminder script stays silent that day, fires the next morning, repeats on the following
    morning, and stops once the learner marks the cycle reviewed;
  * re-processing the last lesson or replaying an earlier lesson does not rebuild/re-track anything.
"""
import importlib.util
import re
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flashcards import archive, pipeline, review, review_state
from flashcards.courses import get_course

from _fake_review_anki import FakeReviewAnki, build_cycle, lessons

ROOT = Path(__file__).resolve().parent.parent
N = archive.CYCLE_SIZE
VIDS = [f"vid{i:08d}" for i in range(1, N + 1)]
COMPLETED = datetime(2026, 10, 7, 21, 30)   # the evening the cycle's last lesson is processed


class _Log:
    def __init__(self):
        self.lines = []

    def __call__(self, msg="", *a, **k):
        self.lines.append(str(msg))

    def stage_done(self, *a, **k):
        pass

    def exception(self, *a, **k):
        pass

    def close(self, msg):
        self.closed = msg


def _load_reminder_script():
    spec = importlib.util.spec_from_file_location("cycle_review_reminder", ROOT / "scripts" / "cycle_review_reminder.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _outcome():
    return SimpleNamespace(items=[SimpleNamespace(term="x", category="vocabulary")], story_text="A story.",
                           rules=[SimpleNamespace(parent_rule="Reported Speech")], model_used="fake")


def test_last_lesson_builds_the_sheet_silently_and_the_reminder_follows_the_next_morning(tmp_path):
    course = get_course("example_course")
    fake = FakeReviewAnki(course.deck_name)
    build_cycle(fake, VIDS)
    archived = {"n": 0}
    sheet = tmp_path / course.id / "cycle_01.html"

    def push_lesson(i):
        archived["n"] = max(archived["n"], i)
        log = _Log()
        result = pipeline._extract_and_push(course, f"Lesson {i}", None, None, log, video_id=VIDS[i - 1])
        return result, log

    with ExitStack() as st:
        st.enter_context(patch.object(archive, "ordered_lessons", side_effect=lambda cid: lessons(VIDS[:archived["n"]])))
        st.enter_context(patch.object(review, "_invoke", fake.invoke))
        st.enter_context(patch.object(review, "REVIEWS_DIR", tmp_path))
        st.enter_context(patch.object(review, "datetime", SimpleNamespace(now=lambda: COMPLETED)))
        st.enter_context(patch("flashcards.single_extract.extract_single", lambda *a, **k: _outcome()))   # the english course extracts in one call
        st.enter_context(patch.object(pipeline, "check_arabic", lambda *a, **k: []))                    # the Arabic check is a model call
        st.enter_context(patch.object(pipeline, "plan_note_additions", lambda *a, **k: []))                # reads Anki, may call the model
        st.enter_context(patch.object(pipeline, "ensure_anki_running", lambda **k: None))
        st.enter_context(patch.object(pipeline, "push_story_card", lambda *a, **k: True))
        st.enter_context(patch.object(pipeline, "plan_rule_updates", lambda *a, **k: []))
        st.enter_context(patch.object(pipeline, "commit_rule_updates", lambda *a, **k: (0, 1)))
        st.enter_context(patch.object(pipeline, "push_new_items", lambda *a, **k: (1, 0)))
        st.enter_context(patch.object(pipeline, "sync", lambda *a, **k: True))
        st.enter_context(patch.object(pipeline, "sync_lesson_tags", lambda *a, **k: None))              # these two read the real Anki
        st.enter_context(patch.object(pipeline, "check_formatting", lambda *a, **k: ([], None)))

        # ---- every lesson before the last: nothing
        for i in range(1, N):
            result, _ = push_lesson(i)
            assert result.ok
        assert not sheet.exists()
        assert review_state.load(tmp_path, course.id) == {"cycles": {}}

        # ---- the last lesson: the cycle is complete
        result, log = push_lesson(N)
        assert result.ok
        assert sheet.exists(), "the last lesson should have built cycle 1's review sheet"
        page = sheet.read_text(encoding="utf-8")
        assert page.count('class="review-story"') == N
        assert 'class="review-pattern-btn"' in page and 'data-cycle="1"' in page
        entry = review_state.load(tmp_path, course.id)["cycles"]["1"]
        assert entry["completed_at"] == COMPLETED.isoformat(timespec="seconds")
        assert entry["reviewed_at"] is None and entry["reminders"] == 0
        assert any("Cycle 1 complete" in line for line in log.lines)
        assert not hasattr(review, "send_toast"), "the review module must not notify at completion any more"

        # ---- re-processing the last lesson, or replaying an earlier lesson: no rebuild, nothing re-tracked
        before = sheet.stat().st_mtime_ns
        push_lesson(N)
        push_lesson(3)
        assert sheet.stat().st_mtime_ns == before
        assert list(review_state.load(tmp_path, course.id)["cycles"]) == ["1"]

    # ---- the reminder task: silent on the last lesson's day, fires the next morning, repeats, stops when reviewed
    script = _load_reminder_script()
    toast = Mock()
    with patch.object(review_state, "DEFAULT_ROOT", tmp_path), patch.object(script, "send_toast", toast), \
            patch.object(script, "ensure_anki_running", lambda **k: None), patch.object(review, "_invoke", fake.invoke):   # the cycle is checked in Anki
        def run_at(when):
            script.datetime = SimpleNamespace(now=lambda: when)
            script.main()

        run_at(datetime(2026, 10, 7, 23, 0))
        toast.assert_not_called()                                   # same day as the last lesson

        run_at(datetime(2026, 10, 8, 9, 0))                         # the next morning
        assert toast.call_count == 1
        title, body = toast.call_args.args[:2]
        assert "Review day" in title and "Cycle 1" in body and "Cycle Review" in body

        run_at(datetime(2026, 10, 8, 14, 0))                        # same day again: not twice
        assert toast.call_count == 1

        run_at(datetime(2026, 10, 9, 9, 0))                         # not reviewed yet: repeat
        assert toast.call_count == 2 and "Reminder 2" in toast.call_args.args[0]

        review_state.mark_reviewed(tmp_path, course.id, 1, datetime(2026, 10, 9, 10, 0))   # the page's button
        run_at(datetime(2026, 10, 10, 9, 0))
        assert toast.call_count == 2                                # stopped
