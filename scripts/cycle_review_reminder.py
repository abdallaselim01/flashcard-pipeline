"""
Morning-after-the-cycle review reminder (and its repeats).

The review day is the day after a cycle's last lesson (archive.CYCLE_SIZE), entirely to review. The
pipeline builds the cycle's review sheet the moment the cycle's last lesson is processed but stays
silent; this script, run every morning by the "FlashcardCycleReviewReminder" scheduled task,
fires the notification: first on the morning after the cycle completed, then every following
morning until the learner presses "I finished the review" at the bottom of the review sheet (or
review_state.MAX_REMINDERS were sent, or the next cycle completes). See review_state.py.

Safe to run by hand any time: it only sends what is due (at most one per course per day).
    python scripts/cycle_review_reminder.py
"""
from __future__ import annotations

import os
import sys

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from datetime import datetime

from flashcards import review, review_state
from flashcards.anki import ensure_anki_running
from flashcards.courses import COURSES
from flashcards.notify import send_toast


def main() -> int:
    now = datetime.now()
    sent = 0
    for course in COURSES.values():
        if not course.track_lessons:
            continue
        due = review_state.due_reminder(review_state.DEFAULT_ROOT, course.id, now)
        if not due:
            print(f"{course.id}: nothing due.")
            continue
        # The saved state only records reminders: the cycle itself lives in Anki. A cycle whose cards are gone (the deck was wiped and
        # not replayed yet) gets no reminder, whatever the state says.
        ensure_anki_running(log=print)
        if not review.cycle_in_anki(course, due["cycle_no"]):
            print(f"{course.id}: cycle {due['cycle_no']} is not in Anki any more -- no reminder.")
            continue
        title, body = review_state.reminder_message(due)
        print(f"{course.id}: cycle {due['cycle_no']} reminder {due['reminder_no']}/{due['of']} -> {title}")
        send_toast(title, body, log=print)
        review_state.record_reminder(review_state.DEFAULT_ROOT, course.id, due["cycle_no"], now)
        sent += 1
    print(f"Done: {sent} reminder(s) sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
