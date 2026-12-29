"""Wiping a course's cards from Anki so its lessons can be replayed from scratch.

One command, `python -m flashcards.cli wipe [course_id] [--yes]`, instead of a hand-run sequence: it counts what is in scope,
backs the deck up BEFORE deleting anything (an .apkg with scheduling, and a copy of the collection), deletes the course's notes and
its audio files, verifies Anki really holds none of them any more, and restarts the listener so nothing from before the wipe
lives on in its memory. It touches only this course: other courses' decks and audio stay. What is derived from the cards (review
sheets, lesson tags, reminders) follows Anki by itself. What is kept ABOUT the old cards is cleared with them: the course's
incomplete-markers (incomplete.py: a retry of a wiped lesson would add cards nobody asked for) and its extraction snapshots (a record
of what was extracted for cards that no longer exist) -- the snapshots go to the Recycle Bin. Transcripts, archived audio and the AI
cache are kept on purpose: they are what makes the replay cheap.
"""
from __future__ import annotations

import re
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime

from .anki import BACKUPS_ROOT, _invoke, backup_collection
from .config import LISTENER_HOST, LISTENER_PORT
from .courses import COURSES
from . import incomplete
from .extraction_snapshot import SNAPSHOT_DIR
from .retention import recycle
from .runlock import serialized

AUDIO_EXTENSIONS = (".mp3", ".wav", ".ogg", ".m4a", ".opus", ".aac", ".flac")
LISTENER_URL = f"http://{LISTENER_HOST}:{LISTENER_PORT}/"


def course_note_ids(course) -> list[int]:
    return _invoke("findNotes", query=f'"deck:{course.deck_name}"')


def course_media(course) -> list[str]:
    """The audio files this course put in Anki's media folder (named <course id>_...), leaving out those of a course whose id
    merely starts with this one's (example_audio)."""
    others = [c for c in COURSES if c != course.id and c.startswith(course.id + "_")]
    names = _invoke("getMediaFilesNames", pattern=f"{course.id}_*")
    return [n for n in names if n.lower().endswith(AUDIO_EXTENSIONS) and not any(n.startswith(o + "_") for o in others)]


def scope(course) -> dict:
    return {"deck": course.deck_name, "notes": len(course_note_ids(course)), "audio": len(course_media(course))}


@serialized("wipe")  # never while a lesson or a repair is writing to the same deck
def wipe_course(course, log=print) -> dict:
    """Backs up, deletes the course's notes and audio, and verifies. Raises (before deleting anything if it is the backup) rather
    than leave a half-done wipe unnoticed."""
    ids, media = course_note_ids(course), course_media(course)
    backup_dir = BACKUPS_ROOT / f"{datetime.now():%Y%m%d_%H%M%S}_pre_wipe_{course.id}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    if ids:
        package = backup_dir / (re.sub(r'[\\/:*?"<>|]', "_", course.deck_name) + ".apkg")
        ok = _invoke("exportPackage", deck=course.deck_name, path=str(package), includeSched=True)
        if not ok or not package.exists() or package.stat().st_size == 0:
            raise RuntimeError(f"The backup of {course.deck_name} failed -- nothing was deleted.")
        log(f"  Backed up {len(ids)} notes -> {package}")
    backup_collection(reason=f"pre_wipe_{course.id}")
    for i in range(0, len(ids), 500):
        _invoke("deleteNotes", notes=ids[i:i + 500])
    for name in media:
        _invoke("deleteMediaFile", filename=name)
    left_notes, left_media = len(course_note_ids(course)), len(course_media(course))
    if left_notes or left_media:
        raise RuntimeError(f"Wipe incomplete: {left_notes} notes and {left_media} audio files are still in Anki.")
    markers = incomplete.clear_course(course.id)
    from . import stays
    stays.clear_course(course.id)
    snapshots = SNAPSHOT_DIR / course.id
    if snapshots.is_dir():
        recycle(snapshots)
        log(f"  Extraction snapshots of {course.id} sent to the Recycle Bin.")
    if markers:
        log(f"  Cleared {markers} incomplete-marker(s) of {course.id}.")
    return {"notes": len(ids), "audio": len(media), "backup": str(backup_dir)}


def _listener_pids() -> list[int]:
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match 'flashcards\\.listener' } "
          "| ForEach-Object { $_.ProcessId }")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return [int(x) for x in out.split() if x.isdigit()]


def _listener_answers() -> bool:
    try:
        urllib.request.urlopen(LISTENER_URL, timeout=3)
    except urllib.error.HTTPError:
        return True  # the listener answers "/" with 404: it is up
    except OSError:
        return False
    return True


def restart_listener(log=print, timeout: float = 45.0) -> bool:
    """Ends the listener process; the supervisor (run_listener_supervised.bat) starts a new one within seconds. True once a
    process with a new pid answers. A press on the bookmarklet during the restart is lost."""
    old = _listener_pids()
    if not old:
        log("  The listener is not running -- nothing to restart.")
        return False
    for pid in old:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(2)
        new = [p for p in _listener_pids() if p not in old]
        if new and _listener_answers():
            log(f"  Listener restarted (pid {new[0]}).")
            return True
    log("  \u26a0 The listener did not come back by itself -- start it with: Start-Process explorer.exe start_listener_silent.vbs")
    return False