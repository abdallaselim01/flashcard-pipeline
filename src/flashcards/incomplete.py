"""Lessons that finished with taught words still without a card, and when each is tried again.

Why it exists: the completion pass (completion.py) adds a taught word the extraction missed, but it can only do that while a model
answers. When every model of the chain is overloaded for longer than the pass waits, the run used to go on, report success and
leave the lesson short of cards with nothing to put it right later. Now the pipeline marks such a lesson here, the run's message
says INCOMPLETE, and the listener replays the lesson by itself with growing pauses (listener._retry_due_lessons). A replay is
cheap: every model answer already received is in the AI cache, so only the stages that failed call a model.

One small JSON file per lesson under data/incomplete/<course>/<video_id>.json:
  state    "pending" (a retry is scheduled at next_try) | "gave_up" (all automatic retries used) | "stopped" (see `reason`:
           the Gemini quota was closed, so waiting would not help -- the person presses the bookmarklet when it reopens)
  attempts how many automatic retries have been started
  words    the taught words found without a card at the end of the last run ([] when the check itself could not run)

The marker exists only while the lesson is incomplete: a run that finishes complete deletes it, and wiping a course deletes its
markers (their lessons are about to be replayed from scratch by the person, in order -- never by this module).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .disposal import recycle

INCOMPLETE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "incomplete"

# pause before automatic retry number 1, 2, 3, 4 (counted from the end of the previous run); after the last one the lesson is given up
RETRY_DELAYS_MINUTES = (10, 30, 90, 240)

PENDING, GAVE_UP, STOPPED = "pending", "gave_up", "stopped"


def _path(course_id: str, video_id: str) -> Path:
    return INCOMPLETE_DIR / course_id / f"{video_id}.json"


def _write(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def load(course_id: str, video_id: str) -> dict | None:
    try:
        return json.loads(_path(course_id, video_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def mark(course_id: str, video_id: str, title: str, words: list[str], now: float | None = None) -> dict:
    """The run that just ended left the lesson incomplete: record it and schedule the next retry (or give up). Keeps the count of
    retries already made, so a retry that ends incomplete again moves on to the next, longer pause."""
    now = time.time() if now is None else now
    old = load(course_id, video_id) or {}
    attempts = int(old.get("attempts", 0))
    since = old.get("since") if old.get("state") == PENDING else None     # when this stay in the pipeline began
    record = {"course": course_id, "video_id": video_id, "title": title, "words": list(words), "attempts": attempts, "since": since or now,
              "last_run": now, "state": PENDING, "next_try": None, "reason": ""}
    if attempts >= len(RETRY_DELAYS_MINUTES):
        record["state"] = GAVE_UP
    else:
        record["next_try"] = now + RETRY_DELAYS_MINUTES[attempts] * 60
    _write(_path(course_id, video_id), record)
    return record


def note_retry(course_id: str, video_id: str, now: float | None = None) -> dict | None:
    """An automatic retry is being started. Counts it, and schedules the NEXT one right away as a safety net: if this run dies
    before it can call mark(), the lesson is still tried again later instead of being forgotten."""
    now = time.time() if now is None else now
    record = load(course_id, video_id)
    if record is None:
        return None
    record["attempts"] = int(record.get("attempts", 0)) + 1
    record["state"] = PENDING
    record["next_try"] = now + RETRY_DELAYS_MINUTES[min(record["attempts"], len(RETRY_DELAYS_MINUTES)) - 1] * 60
    _write(_path(course_id, video_id), record)
    return record


def stop(course_id: str, video_id: str, reason: str) -> None:
    """No more automatic retries for this lesson until the person runs it again (a run that completes removes the marker)."""
    record = load(course_id, video_id)
    if record is None:
        return
    record.update(state=STOPPED, next_try=None, reason=reason)
    _write(_path(course_id, video_id), record)


def clear(course_id: str, video_id: str) -> bool:
    """The lesson is complete: forget it. True if there was a marker."""
    try:
        path = _path(course_id, video_id)
        if not path.exists():
            return False
        recycle(path)
        return True
    except OSError:
        return False


def clear_course(course_id: str) -> int:
    """Forget every marker of a course (its cards were wiped). Returns how many."""
    folder = INCOMPLETE_DIR / course_id
    removed = 0
    if folder.is_dir():
        for p in folder.glob("*.json"):
            try:
                recycle(p)
                removed += 1
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError:
            pass
    return removed


def all_markers(course_id: str | None = None) -> list[dict]:
    """Every marker (of one course, or of all), oldest run first."""
    if course_id:
        folders = [INCOMPLETE_DIR / course_id]
    else:
        folders = list(INCOMPLETE_DIR.iterdir()) if INCOMPLETE_DIR.is_dir() else []
    out = []
    for folder in folders:
        for p in (folder.glob("*.json") if folder.is_dir() else []):
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return sorted(out, key=lambda r: r.get("last_run", 0))


def due(now: float | None = None) -> list[dict]:
    """Markers whose retry time has come."""
    now = time.time() if now is None else now
    return [r for r in all_markers() if r.get("state") == PENDING and r.get("next_try") and r["next_try"] <= now]


def describe(record: dict) -> str:
    """One line for `status`."""
    words = ", ".join(record.get("words") or []) or "the check for missing words could not run"
    state = record.get("state")
    if state == PENDING and record.get("next_try"):
        when = time.strftime("%H:%M", time.localtime(record["next_try"]))
        tail = f"next automatic retry about {when} (retry {int(record.get('attempts', 0)) + 1} of {len(RETRY_DELAYS_MINUTES)})"
    elif state == GAVE_UP:
        tail = f"gave up after {len(RETRY_DELAYS_MINUTES)} automatic retries -- press the bookmarklet on it again"
    else:
        tail = f"stopped: {record.get('reason') or 'no more automatic retries'}"
    return f"{record.get('video_id')}: {words} -- {tail}"