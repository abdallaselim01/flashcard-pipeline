"""
Weekly speaking-practice reminder (phase 3 of the teacher's study method):
once a week, prompts a Windows toast asking for a short voice recording --
freely summarizing impressions of the latest cycle, no script -- and drops
this cycle's target words next to it as a reminder of what's worth
mentioning. Recording itself and processing (transcription + correction)
are separate steps; see scripts/process_voice_notes.py.

Registered as a weekly Scheduled Task by scripts/register_tasks.py,
same pattern as scripts/scheduled_backup.py and deck_health_check.py.
"""
from __future__ import annotations

import os
import sys

from flashcards.languages import TARGET_LANGUAGE  # noqa: E402
from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from pathlib import Path

from flashcards.anki import ensure_anki_running
from flashcards.courses import DEFAULT_COURSE_ID, get_course
from flashcards.notify import send_toast
from flashcards.review import current_cycle_no, cycle_writing_words

COURSE_ID = DEFAULT_COURSE_ID
INBOX_ROOT = Path(__file__).resolve().parent.parent / "data" / "voice_notes"


def main() -> int:
    course = get_course(COURSE_ID)
    # Launch Anki first if it is closed (same helper the pipeline and deck_health_check
    # use), so a scheduled run does not die with 'Could not reach AnkiConnect'. The current
    # cycle is read from Anki's cards, so this comes before it.
    ensure_anki_running(log=print)
    cycle_no = current_cycle_no(course)
    inbox = INBOX_ROOT / course.id / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)

    if cycle_no is None:
        print("No completed cycle yet -- skipping this week's voice prompt.")
        return 0

    words = cycle_writing_words(course, cycle_no)
    words_line = ", ".join(words[:8]) + (", ..." if len(words) > 8 else "")
    print(f"Cycle {cycle_no} target words: {words}")
    print(f"Inbox: {inbox}")

    send_toast(
        "Weekly voice note time 🎙️",
        f"Record yourself for a minute or two speaking {TARGET_LANGUAGE} about cycle {cycle_no} "
        f"(helpful words: {words_line}). Drop the file here:\n{inbox}",
        log=print,
    )
    print("Reminder sent.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
