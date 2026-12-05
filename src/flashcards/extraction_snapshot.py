"""What the pipeline extracted for each lesson, kept on disk.

Every run of the extraction (a new lesson from the bookmarklet, or a `replay`) saves the items it ended
up with -- after grounding, repair and proofreading, before anything is pushed -- to
data/audit_audio/extractions/<course>/<video_id>.json. Cards already in Anki that the pipeline no longer
extracts from the audio are then easy to find (scripts/compare_extraction.py): they are either wrong, or
were never taught. A snapshot is a record only: nothing reads it back into the pipeline. It carries the fingerprint of the prompts and API
settings it was made under (fingerprint.py), so analysis can tell an old snapshot from a current one.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

from .fingerprint import prompt_fingerprint

SNAPSHOT_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "audit_audio" / "extractions"


def snapshot_path(course_id: str, video_id: str) -> Path:
    return SNAPSHOT_DIR / course_id / f"{video_id}.json"


def save_snapshot(course_id: str, video_id: str, title: str, items) -> Path:
    """`items` are VocabItem models (or plain dicts)."""
    path = snapshot_path(course_id, video_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = [i.model_dump() if hasattr(i, "model_dump") else dict(i) for i in items]
    payload = {"video_id": video_id, "title": title, "saved_at": datetime.datetime.now().isoformat(timespec="seconds"),
               "fingerprint": prompt_fingerprint(), "items": dumped}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def is_current(snapshot: dict) -> bool:
    """True if the snapshot was made under the prompts and API settings in force now (one saved before fingerprints existed is not)."""
    return snapshot.get("fingerprint") == prompt_fingerprint()


def load_snapshot(course_id: str, video_id: str) -> dict | None:
    path = snapshot_path(course_id, video_id)
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else None
