"""The listener processes lessons ONE AT A TIME, in trigger order.

Two lessons running at once would race on the cumulative rule cards in Anki (read-modify-write, so one
lesson's update could be lost), on lesson numbering, and on the shared model quota. Every bookmarklet
click is therefore queued and a single worker drains the queue."""
import threading
import time

import pytest

from flashcards import listener

URL = "https://www.youtube.com/watch?v={}"


@pytest.fixture
def worker(monkeypatch):
    """Fake pipeline that records overlap and order; waits for the queue to drain on teardown."""
    state = {"running": 0, "max_running": 0, "order": [], "gate": threading.Event()}
    toasts = []

    def fake_process(url, course_id):
        state["running"] += 1
        state["max_running"] = max(state["max_running"], state["running"])
        state["order"].append(url.rsplit("=", 1)[1])
        state["gate"].wait(2)
        time.sleep(0.02)
        state["running"] -= 1
        return type("R", (), {"ok": True, "message": "done"})()

    monkeypatch.setattr(listener, "process_lesson", fake_process)
    monkeypatch.setattr(listener, "send_toast", lambda *a, **k: toasts.append(a))
    state["toasts"] = toasts
    yield state
    state["gate"].set()
    listener._jobs.join()


def _wait_idle():
    deadline = time.time() + 5
    while listener._active_runs and time.time() < deadline:
        time.sleep(0.01)
    assert listener._active_runs == 0


def test_lessons_never_overlap_and_run_in_the_order_they_were_triggered(worker):
    ids = [f"vid{i:08d}" for i in range(4)]   # 11-character video ids
    results = [listener.enqueue_lesson(URL.format(v), "example_course") for v in ids]
    assert [r[0] for r in results] == ["queued"] * 4
    assert [r[1] for r in results] == [1, 2, 3, 4]       # position 1 starts now, the rest wait
    worker["gate"].set()
    _wait_idle()
    assert worker["max_running"] == 1                    # never two lessons at once
    assert worker["order"] == ids                        # FIFO
    assert len(worker["toasts"]) == 4                    # every lesson reports its own result


def test_a_second_click_on_a_lesson_that_is_queued_or_running_is_ignored(worker):
    first = listener.enqueue_lesson(URL.format("abcdefghijk"), "example_course")
    again = listener.enqueue_lesson(URL.format("abcdefghijk"), "example_course")
    other_course = listener.enqueue_lesson(URL.format("abcdefghijk"), "example_audio")
    assert first == ("queued", 1) and again == ("duplicate", 0)
    assert other_course[0] == "queued"                   # same video in another course is a different job
    worker["gate"].set()
    _wait_idle()
    assert worker["order"].count("abcdefghijk") == 2     # once per course, not three times


def test_a_lesson_can_be_triggered_again_after_it_finished(worker):
    worker["gate"].set()
    assert listener.enqueue_lesson(URL.format("zzzzzzzzzzz"), "example_course")[0] == "queued"
    _wait_idle()
    assert listener.enqueue_lesson(URL.format("zzzzzzzzzzz"), "example_course")[0] == "queued"
    _wait_idle()
    assert worker["order"] == ["zzzzzzzzzzz"] * 2


def test_the_code_reload_watcher_sees_queued_lessons_as_busy(worker):
    listener.enqueue_lesson(URL.format("bbbbbbbbbbb"), "example_course")
    listener.enqueue_lesson(URL.format("ccccccccccc"), "example_course")
    assert listener._active_runs == 2                    # running + waiting: a restart now would lose the queue
    worker["gate"].set()
    _wait_idle()


def test_a_crashing_lesson_does_not_kill_the_worker_or_block_the_next_one(monkeypatch):
    calls, toasts = [], []

    def flaky(url, course_id):
        calls.append(url)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return type("R", (), {"ok": True, "message": "fine"})()

    monkeypatch.setattr(listener, "process_lesson", flaky)
    monkeypatch.setattr(listener, "send_toast", lambda title, message, ok, log: toasts.append((title, ok)))
    listener.enqueue_lesson(URL.format("ddddddddddd"), "example_course")
    listener.enqueue_lesson(URL.format("eeeeeeeeeee"), "example_course")
    _wait_idle()
    assert len(calls) == 2
    assert toasts == [("Flashcard pipeline: FAILED", False), ("Flashcard pipeline: done", True)]
