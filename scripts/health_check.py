"""Hourly scheduled task: looks, repairs, and notifies only about what is still wrong (src/flashcards/health.py)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from flashcards import health  # noqa: E402
from flashcards.config import load_env  # noqa: E402
from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def mirror_drift(root: Path = ROOT, mirror: Path | None = None) -> str:
    """One sentence when the public copy is behind the project, "" otherwise. It only looks: nothing is copied or pushed."""
    mirror = mirror or root / "flashcard-pipeline-publish"
    if not (mirror / ".git").exists():
        return ""
    r = subprocess.run(["git", "-C", str(mirror), "log", "-1", "--format=%ct"], capture_output=True, text=True, timeout=30,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not r.stdout.strip().isdigit():
        return ""
    since, behind = int(r.stdout.strip()), []
    for folder in ("src", "tests", "scripts"):
        for f in sorted((root / folder).rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts or f.stat().st_mtime <= since:
                continue
            twin = mirror / f.relative_to(root)
            if not twin.exists() or twin.read_bytes() != f.read_bytes():
                behind.append(f.relative_to(root).as_posix())
    return f"the public copy is behind: {len(behind)} file(s), e.g. {', '.join(behind[:3])}" if behind else ""


if __name__ == "__main__":
    log_to_file_when_silent(__file__)
    load_env()
    print(f"open issues: {sorted(health.run().get('issues', {})) or 'none'}")
    try:
        note = mirror_drift()
    except (OSError, subprocess.SubprocessError) as e:
        note = f"the public copy could not be compared: {type(e).__name__}"
    if note:
        print(note)
