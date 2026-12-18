"""Where a silent scheduled run writes what it prints.

The scheduled tasks start under pythonw.exe, which has no console: stdout and stderr are None. Each script calls
log_to_file_when_silent(__file__) first, which sends both to logs/tasks/<script>.log -- one file per task, so runs that overlap in
time no longer interleave in one shared log, and each file is rotated at 1 MB (the old half becomes <script>.old.log). From a console
the call does nothing and the script prints as usual.
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

from .redact import RedactingStream

LOG_DIR = Path(__file__).resolve().parent.parent.parent / "logs" / "tasks"
MAX_BYTES = 1_000_000


def log_path(script_file: str) -> Path:
    return LOG_DIR / f"{Path(script_file).stem}.log"


def _rotate(path: Path) -> None:
    if path.exists() and path.stat().st_size > MAX_BYTES:
        path.replace(path.with_name(path.stem + ".old.log"))


def log_to_file_when_silent(script_file: str) -> None:
    """Under pythonw.exe: stdout/stderr -> the script's own log file, with a header line for this run."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = log_path(script_file)
    _rotate(path)
    handle = open(path, "a", encoding="utf-8", buffering=1)
    handle.write("\n===== {} =====\n".format(datetime.now().isoformat(timespec="seconds")))
    sys.stdout = sys.stderr = RedactingStream(handle)
