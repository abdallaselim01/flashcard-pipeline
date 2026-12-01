"""review_state: when a cycle completed, whether it was reviewed, and which reminder is due."""
from datetime import datetime, timedelta

from flashcards import review_state as rs

MORNING = lambda d: datetime(2026, 10, d, 9, 0)  # noqa: E731


def test_nothing_is_due_without_a_tracked_cycle(tmp_path):
    assert rs.due_reminder(tmp_path, "c", MORNING(5)) is None


def test_the_reminder_is_not_due_on_the_day_the_cycle_completed_but_is_due_the_next_morning(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 23, 50))
    assert rs.due_reminder(tmp_path, "c", datetime(2026, 10, 1, 23, 59)) is None   # still day 7
    assert rs.due_reminder(tmp_path, "c", MORNING(2)) == {"cycle_no": 3, "reminder_no": 1, "of": rs.MAX_REMINDERS}


def test_it_repeats_each_following_morning_but_never_twice_in_one_day(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))
    rs.record_reminder(tmp_path, "c", 3, MORNING(2))
    assert rs.due_reminder(tmp_path, "c", MORNING(2) + timedelta(hours=6)) is None   # already reminded today
    assert rs.due_reminder(tmp_path, "c", MORNING(3))["reminder_no"] == 2


def test_it_stops_once_the_learner_marks_the_cycle_reviewed(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))
    rs.mark_reviewed(tmp_path, "c", 3, MORNING(2))
    assert rs.due_reminder(tmp_path, "c", MORNING(3)) is None


def test_it_stops_after_the_maximum_number_of_reminders(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))
    for day in range(2, 2 + rs.MAX_REMINDERS):
        assert rs.due_reminder(tmp_path, "c", MORNING(day)) is not None
        rs.record_reminder(tmp_path, "c", 3, MORNING(day))
    assert rs.due_reminder(tmp_path, "c", MORNING(2 + rs.MAX_REMINDERS)) is None


def test_only_the_newest_cycle_is_reminded_about(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))           # never reviewed ...
    rs.mark_generated(tmp_path, "c", 4, datetime(2026, 10, 9, 20, 0))           # ... and a newer one completed
    due = rs.due_reminder(tmp_path, "c", MORNING(10))
    assert due["cycle_no"] == 4 and due["reminder_no"] == 1


def test_the_newest_cycle_is_the_one_completed_last_not_the_highest_number(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))
    rs.mark_reviewed(tmp_path, "c", 3, MORNING(2))
    rs.mark_generated(tmp_path, "c", 1, datetime(2026, 10, 9, 20, 0))           # replayed from the start after a wipe
    due = rs.due_reminder(tmp_path, "c", MORNING(10))
    assert due["cycle_no"] == 1 and due["reminder_no"] == 1


def test_completing_a_cycle_again_starts_a_fresh_round(tmp_path):
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 1, 20, 0))
    rs.record_reminder(tmp_path, "c", 3, MORNING(2))
    rs.mark_reviewed(tmp_path, "c", 3, MORNING(2))
    rs.mark_generated(tmp_path, "c", 3, datetime(2026, 10, 5, 8, 0))            # the deck was wiped and the cycle replayed
    e = rs.load(tmp_path, "c")["cycles"]["3"]
    assert e["completed_at"].startswith("2026-10-05") and e["reminders"] == 0 and e["reviewed_at"] is None
    assert rs.due_reminder(tmp_path, "c", MORNING(6))["cycle_no"] == 3


def test_a_corrupt_state_file_is_treated_as_empty(tmp_path):
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "state.json").write_text("{not json", encoding="utf-8")
    assert rs.load(tmp_path, "c") == {"cycles": {}}
    rs.mark_generated(tmp_path, "c", 1, MORNING(1))  # and it can be written over
    assert "1" in rs.load(tmp_path, "c")["cycles"]


def test_reminder_messages_fit_a_toast_and_name_the_cycle():
    first = rs.reminder_message({"cycle_no": 3, "reminder_no": 1, "of": 5})
    again = rs.reminder_message({"cycle_no": 3, "reminder_no": 2, "of": 5})
    for title, body in (first, again):
        assert len(body) <= 200 and "Cycle Review" in body
    assert "3" in first[1] and "Review day" in first[0]
    assert "2 of 5" in again[0] and "3" in again[0]
