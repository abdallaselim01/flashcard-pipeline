"""The browser status page (/status) and the live data behind it (/status/data). Read-only: everything is derived from the
archive, Anki, the cool-down file, the incomplete markers and Windows Task Scheduler; only the running lesson is held in memory."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import archive, incomplete, lesson_audio, models, settings
from .models import REQUEST_TIMEOUT_MS
from .tasks import TASKS

STARTED = time.time()
CURRENT: dict = {}          # the lesson being processed now: url, since, last (finished stage)
_cache: dict = {}
_refreshing: set = set()
CALL: dict = {}             # the model request that is waiting for Google right now
SENT = 0                    # requests of this process that reached Google (what counts as a retry attempt)
LOG = Path(os.environ.get("FLASHCARDS_STATUS_LOG") or models.COOLDOWN_FILE.parent / "status_calls.jsonl")


def _append(row: dict) -> None:
    """Best effort: the status page never breaks a lesson."""
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            LOG.write_text("".join(LOG.read_text(encoding="utf-8").splitlines(True)[-2000:]), encoding="utf-8")
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def call_started(model: str, level: str, key: str | None) -> None:
    keys = models._keys()
    CALL.update(kid=models._key_id(key or ""), model=model, level=level, key=keys.index(key) if key in keys else 0, since=time.time(), url=CURRENT.get("url"), step=_current_step())


def call_done(kind: str, error: str = "") -> None:
    global SENT
    if CALL:
        SENT += kind != "net"
        now = time.time()
        _append({**CALL, "t": now, "sec": round(now - CALL["since"], 1), "kind": kind, "error": error[:200]})
        CALL.clear()


def finished(ok: bool, message: str) -> None:
    _append({"t": time.time(), "kind": "run", "ok": ok, "error": str(message)[:200], "url": CURRENT.get("url")})


def _history() -> dict:
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    pacific = timezone(timedelta(hours=-8))          # Google's daily quota resets at midnight Pacific
    try:
        pacific = ZoneInfo("America/Los_Angeles")
    except (KeyError, OSError):
        pass
    day = datetime.now(pacific).replace(hour=0, minute=0, second=0, microsecond=0)
    calls = [r for r in rows if r["kind"] != "run"]
    today = [r.get("key", 0) for r in calls if r["t"] >= day.timestamp()]
    longest = max((r["sec"] for r in calls if r["kind"] == "ok"), default=None)
    return {"calls": calls[-60:], "runs": [r for r in rows if r["kind"] == "run"][-5:][::-1], "longest": longest,
            "used": [today.count(i) for i in range(len(models._keys()))], "reset": (day + timedelta(days=1)).timestamp()}

STAGES = [("Transcribe", ("load from archive", "fetch", "transcribe")), ("Extract", ("extract", "arabic_check")),
          ("Review", ("verify_vocab_completeness", "coverage", "proofread", "verify_items")),
          ("Rules", ("plan_rule_updates", "plan_note_additions")),
          ("Anki", ("ensure_anki_running", "push_story_card", "commit_rule_updates", "push_new_items", "commit_note_additions")),
          ("Sync", ("sync",))]
TASK_NAMES = {"FlashcardCycleReviewReminder": "Review reminder", "FlashcardProcessVoiceNotes": "Voice notes",
              "FlashcardWeeklyVoicePrompt": "Weekly exercise", "FlashcardDeckHealthCheck": "Deck health check",
              "FlashcardScheduledBackup": "Backup", 
              "FlashcardUpdateLibs": "Library update", "FlashcardTaskWatch": "Task watcher",
              "FlashcardListenerGuard": "Listener guard", "FlashcardHealthCheck": "Health check"}


def start(url: str) -> None:
    CURRENT.update(url=url, since=time.time(), last=None)


def stage(name: str) -> None:
    if CURRENT:
        CURRENT["last"] = name


def end() -> None:
    CURRENT.clear()
    for key, (_, value) in list(_cache.items()):
        _cache[key] = (0, value)          # out of date, but still shown while it is read again


def _current_step() -> int | None:
    if not CURRENT:
        return None
    for i, (_, names) in enumerate(STAGES):
        if CURRENT["last"] in names:
            return min(i + (CURRENT["last"] == names[-1]), len(STAGES) - 1)
    return 0


def _cached(key: str, seconds: int, make):
    hit = _cache.get(key)
    if hit and isinstance(hit[1], dict) and hit[1].get("anki") is False:
        seconds = 5          # "Anki did not answer" is not a fact to keep: it may be starting right now
    if not hit:                           # nothing to show yet: wait for it
        hit = _cache[key] = (time.time(), make())
    elif time.time() - hit[0] > seconds and key not in _refreshing:
        _refreshing.add(key)              # show the last answer now, read the new one behind the page
        threading.Thread(target=_refresh, args=(key, make), daemon=True).start()
    return hit[1]


def _refresh(key: str, make) -> None:
    try:
        _cache[key] = (time.time(), make())
    except Exception as e:  # noqa: BLE001 - the last answer stays; the next look tries again
        print(f"    note: status page could not refresh {key}: {type(e).__name__}: {e}")
    finally:
        _refreshing.discard(key)


def _tasks() -> list | None:
    ps = ("Get-ScheduledTask -TaskName 'Flashcard*' | % { $i = $_ | Get-ScheduledTaskInfo; [pscustomobject]@{n=$_.TaskName;"
          "s=\"$($_.State)\";r=$i.LastTaskResult;t=$(if($i.LastRunTime){$i.LastRunTime.ToString('s')})} } | ConvertTo-Json")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        rows = json.loads(out)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    found = {r["n"]: r for r in (rows if isinstance(rows, list) else [rows])}
    result = []
    for task in TASKS:
        r = found.get(task.name)
        if r is None:
            state = "missing"
        elif r["s"] == "Disabled":
            state = "off"
        elif r["r"] == 267011:
            state = "never"
        else:
            state = "ok" if r["r"] in (*task.ok_results, 267009) else "failed"
        ran = r["t"] if r and state != "never" else None
        result.append({"name": TASK_NAMES.get(task.name, task.name), "state": state, "last": ran})
    return result


def _lessons(course) -> dict:
    from .status import anki_card_counter, lesson_rows
    rows = lesson_rows(course, anki_card_counter(course))
    when = {r.video_id: r.fetched_at for r in archive.ordered_lessons(course.id)}
    known = all(r.cards is not None for r in rows)
    recent = sorted((r for r in rows if r.cards), key=lambda r: when.get(r.video_id) or "", reverse=True)[:settings.get("status.recent_show")]  # processed lessons only
    return {"total": len(rows), "anki": known,
            "done": sum(bool(r.cards) for r in rows) if known else None,
            "cards": sum(r.cards or 0 for r in rows) if known else None,
            "stale": sum(r.transcript == "stale" for r in rows),
            "noaudio": sum(r.transcript == "no audio" for r in rows),
            "recent": [{"video_id": r.video_id, "no": r.no, "title": r.title, "cards": r.cards, "when": when.get(r.video_id)} for r in recent]}


def data(course) -> dict:
    from .monitor import collect
    return collect(course)


from .status_page import PAGE  # noqa: E402,F401
