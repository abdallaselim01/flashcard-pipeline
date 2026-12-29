"""The lessons that entered the pipeline and have not finished well yet (the queue of the status page, as on Life Compass).
One small file per lesson: it stays through a crash or a failure, so running the lesson again continues the same attempt log,
and it is removed when a run finishes complete. The listener retries what is left here (listener._retry_failed_lessons). Best effort: never breaks a lesson."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import settings

STAYS_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "stays"


def _path(course_id: str, video_id: str) -> Path:
    return STAYS_DIR / course_id / f"{video_id}.json"


def load(course_id: str, video_id: str) -> dict | None:
    try:
        return json.loads(_path(course_id, video_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(record: dict) -> None:
    try:
        path = _path(record["course"], record["video_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def enter(course_id: str, video_id: str, url: str, now: float | None = None) -> None:
    """A run starts: keep the time the lesson first entered; no error recorded means "running or cut off"."""
    now = time.time() if now is None else now
    old = load(course_id, video_id) or {}
    _write({"course": course_id, "video_id": video_id, "url": url, "since": old.get("since") or now,
            "failures": old.get("failures", 0), "retries": 0 if old.get("gave_up") else old.get("retries", 0),
            "tries": 0 if old.get("gave_up") else old.get("tries", 0), "gave_up": False, "sent": None, "error": None, "last_run": now})


def leave(course_id: str, video_id: str) -> None:
    """The run finished complete."""
    try:
        _path(course_id, video_id).unlink(missing_ok=True)
    except OSError:
        pass


def failed(course_id: str, video_id: str, error: str, now: float | None = None, sent: bool | None = None) -> None:
    record = load(course_id, video_id)
    if record:
        record.update(failures=record.get("failures", 0) + 1, error=str(error)[:300], sent=sent, last_run=time.time() if now is None else now)
        _write(record)


def retry_delay(retries: int) -> float:
    """5, 10, 20, 40 minutes, then at most an hour (settings.json, retry), as on Life Compass."""
    return float(min(settings.get("retry.base_delay_seconds") * 2 ** max(0, retries), settings.get("retry.max_delay_seconds")))


def note_retry(course_id: str, video_id: str, count: bool) -> None:
    record = load(course_id, video_id)
    if record:
        record.update(tries=record.get("tries", 0) + 1, retries=record.get("retries", 0) + bool(count), last_run=time.time())
        _write(record)


def give_up(course_id: str, video_id: str) -> None:
    record = load(course_id, video_id)
    if record:
        record["gave_up"] = True
        _write(record)


def courses() -> list[str]:
    return sorted(p.name for p in STAYS_DIR.glob("*") if p.is_dir())


def all_stays(course_id: str) -> list[dict]:
    found = (load(course_id, p.stem) for p in sorted((STAYS_DIR / course_id).glob("*.json")))
    return [r for r in found if r]


def clear_course(course_id: str) -> None:
    for r in all_stays(course_id):
        leave(course_id, r["video_id"])
