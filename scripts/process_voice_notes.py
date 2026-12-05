"""
Processes any new weekly voice recordings dropped in data/voice_notes/
<course_id>/inbox/ (see scripts/weekly_voice_prompt.py for the reminder
that points there): sends each one to Gemini for transcription + light
correction + a check of which of the latest cycle's target words were
used (production.transcribe_and_check), writes a review-styled HTML
result page, and moves the source recording into inbox/done/ so it's
never re-processed.

Run manually any time after recording:
    python scripts/process_voice_notes.py

Also registered as a daily Scheduled Task (scripts/register_tasks.py) so a recording
left any day of the week gets processed by the next morning, without
needing to remember to run this by hand.
"""
from __future__ import annotations

import os
import sys

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

import datetime
from pathlib import Path

from flashcards.config import load_env

from flashcards.anki import ensure_anki_running
from flashcards.courses import DEFAULT_COURSE_ID, get_course
from flashcards.notify import send_toast
from flashcards.review import current_cycle_no, cycle_writing_words, render_voice_result_html
from flashcards.production import transcribe_and_check

COURSE_ID = DEFAULT_COURSE_ID
VOICE_ROOT = Path(__file__).resolve().parent.parent / "data" / "voice_notes"
AUDIO_EXTENSIONS = {".mp3", ".m4a", ".wav", ".ogg", ".webm", ".aac"}


def _pending_recordings(inbox: Path) -> list[Path]:
    if not inbox.is_dir():
        return []
    return sorted(
        p for p in inbox.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS
    )


def main() -> int:
    load_env()
    course = get_course(COURSE_ID)
    course_root = VOICE_ROOT / course.id
    inbox = course_root / "inbox"
    done_dir = inbox / "done"
    results_dir = course_root / "results"
    inbox.mkdir(parents=True, exist_ok=True)
    done_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    recordings = _pending_recordings(inbox)
    if not recordings:
        print("No new voice recordings to process.")
        return 0

    ensure_anki_running(log=print)  # the current cycle is read from Anki's cards
    cycle_no = current_cycle_no(course) or 0
    words = cycle_writing_words(course, cycle_no) if cycle_no else []
    print(f"Cycle {cycle_no} target words: {words}")

    processed, failed = 0, 0
    for rec in recordings:
        print(f"\nProcessing {rec.name} ...")
        try:
            result = transcribe_and_check(course, str(rec), words, log=print)
            timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = results_dir / f"{timestamp}_{rec.stem}.html"
            out_path.write_text(
                render_voice_result_html(course.id, cycle_no, rec.name, result),
                encoding="utf-8",
            )
            rec.rename(done_dir / rec.name)
            print(f"  OK -- result: {out_path}")
            send_toast(
                "Voice note checked 🎧",
                f"{rec.name} -- result sheet here:\n{out_path}",
                log=print,
            )
            processed += 1
        except Exception as e:
            print(f"  X FAILED: {e}")
            failed += 1

    print(f"\nDone: {processed} processed, {failed} failed.")
    if failed:
        send_toast(
            "Voice note check failed",
            f"{failed} recording(s) failed -- see logs/tasks/process_voice_notes.log.",
            ok=False,
            log=print,
        )
    return 1 if failed and not processed else 0


if __name__ == "__main__":
    raise SystemExit(main())
