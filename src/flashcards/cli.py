#!/usr/bin/env python3
"""
Usage:
    python -m flashcards.cli "https://youtu.be/VIDEO_ID" [course_id]
    python -m flashcards.cli replay <video_id> [course_id] [--retranscribe]
    python -m flashcards.cli review <cycle_no> [course_id]
    python -m flashcards.cli retag [course_id]
    python -m flashcards.cli wipe [course_id] [--yes]
    python -m flashcards.cli recheck <lesson_no> [course_id] [--apply]
    python -m flashcards.cli status [course_id]

course_id defaults to the project's default course (courses.DEFAULT_COURSE_ID). Other courses: any id in courses/__init__.py (for example "example_audio", "example_captions").

"status" is a read-only picture derived on the spot from the archive, Anki, the quota cool-downs and the listener port: which
archived lessons have cards, which wait to be replayed, how many transcripts the next replay must redo, whether the quota is open.

"retag" re-derives every card's lesson/cycle tags from the archive (the pipeline does it after
every push; run it by hand after changing archive.CYCLE_SIZE).

"recheck" runs the Arabic check (arabic_check.py) by hand on the cards an earlier lesson made before that check existed:
it reads them from Anki against the lesson's saved transcript and shows the corrections it would make (one model call, cached).
--apply backs the collection up, writes them and syncs.

"wipe" deletes the course's cards and audio from Anki (after backing them up), checks that it worked and restarts the
listener; it asks you to type WIPE first unless --yes is given. Other courses are untouched.

Run this on your own machine (not a cloud server) after finishing a lesson.
Requires: yt-dlp installed, Anki open with AnkiConnect, .env configured.

For a one-click trigger instead of pasting the URL manually, see
listener.py + the browser bookmarklet in README.md.

The "replay" subcommand re-runs extraction+push for a lesson that was
already fetched at some point (its content is saved locally -- see
archive.py) WITHOUT re-downloading it from YouTube. Use this when a run
got through fetching but failed at extraction or the Anki push -- pass
the video_id from that failed run's log line (not the full URL).
For audio-transcript courses (example_course) the archived audio AND transcript are reused;
--retranscribe makes a fresh transcript from the archived audio instead.
"""
from __future__ import annotations

import sys

# Windows consoles often default to a codepage that can't encode Arabic
# (lesson titles, Arabic meanings, etc.) -- force UTF-8 so printing never
# crashes mid-run instead of just showing mojibake.
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from .config import load_env

from .anki import ensure_anki_running, sync
from .arabic_recheck import recheck_lesson
from .pipeline import process_lesson, replay_lesson
from .courses import DEFAULT_COURSE_ID, get_course
from .review import generate_cycle_review
from .status import show as show_status
from .tagsync import sync_lesson_tags
from .wipe import restart_listener, scope, wipe_course


def main() -> int:
    load_env()

    args = sys.argv[1:]

    if not args:
        print(__doc__)
        return 1

    if args[0] == "wipe":
        rest = [a for a in args[1:] if a != "--yes"]
        if len(rest) > 1:
            print(__doc__)
            return 1
        course = get_course(rest[0] if rest else DEFAULT_COURSE_ID)
        ensure_anki_running(log=print)
        found = scope(course)
        print(f"{found['deck']}: {found['notes']} notes and {found['audio']} audio files will be deleted (backed up first).")
        if "--yes" not in args and input("Type WIPE to continue: ").strip() != "WIPE":
            print("Cancelled -- nothing was deleted.")
            return 1
        done = wipe_course(course, log=print)
        print(f"Deleted {done['notes']} notes and {done['audio']} audio files. Backup: {done['backup']}")
        restart_listener(log=print)
        return 0

    if args[0] == "recheck":
        # "recheck <lesson_no> [course_id] [--apply]"
        rest = [a for a in args[1:] if a != "--apply"]
        if len(rest) not in (1, 2) or not rest[0].isdigit():
            print(__doc__)
            return 1
        course = get_course(rest[1] if len(rest) == 2 else DEFAULT_COURSE_ID)
        ensure_anki_running(log=print)
        records = recheck_lesson(course, int(rest[0]), apply="--apply" in args, log=print)
        if "--apply" in args and any(r["applied"] for r in records):
            print("sync:", sync())
        return 0

    if args[0] == "retag":
        # "retag [course_id]"
        if len(args) not in (1, 2):
            print(__doc__)
            return 1
        course = get_course(args[1] if len(args) == 2 else DEFAULT_COURSE_ID)
        ensure_anki_running(log=print)
        changed = sync_lesson_tags(course)
        if changed:
            print("sync:", sync())
        print(f"{changed} card(s) retagged.")
        return 0

    if args[0] == "status":
        # "status [course_id]" -- read-only; does not start Anki
        if len(args) not in (1, 2):
            print(__doc__)
            return 1
        return show_status(get_course(args[1] if len(args) == 2 else DEFAULT_COURSE_ID))

    if args[0] == "review":
        # "review <cycle_no> [course_id]"
        if len(args) not in (2, 3):
            print(__doc__)
            return 1
        cycle_no = int(args[1])
        course_id = args[2] if len(args) == 3 else DEFAULT_COURSE_ID
        path = generate_cycle_review(get_course(course_id), cycle_no)
        print(f"Review sheet written: {path}")
        return 0

    if args[0] == "replay":
        # "replay <video_id> [course_id] [--retranscribe]"
        retranscribe = "--retranscribe" in args
        args = [a for a in args if a != "--retranscribe"]
        if len(args) not in (2, 3):
            print(__doc__)
            return 1
        video_id = args[1]
        course_id = args[2] if len(args) == 3 else DEFAULT_COURSE_ID
        result = replay_lesson(video_id, course_id, retranscribe=retranscribe)
    else:
        # "<url> [course_id]"
        if len(args) not in (1, 2):
            print(__doc__)
            return 1
        url = args[0]
        course_id = args[1] if len(args) == 2 else DEFAULT_COURSE_ID
        result = process_lesson(url, course_id)

    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
