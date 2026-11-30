"""Daily check that the Scheduled Tasks (src/flashcards/tasks.py) are registered, ran when they should and did not fail.

A task that quietly fails every week (the weekly voice prompt did, three times, because Anki was closed) is invisible until
someone looks; this looks, and shows a toast naming what is wrong. Exit code 1 means "found a problem", 0 means all well.
"""
from __future__ import annotations

import sys

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")

from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from flashcards.notify import send_toast  # noqa: E402
from flashcards.task_dispatch import read_infos  # noqa: E402
from flashcards.tasks import TASKS, problems  # noqa: E402

def main() -> int:
    found = problems(read_infos(), datetime.now())
    if not found:
        print(f"All {len(TASKS)} scheduled tasks look healthy.")
        return 0
    for line in found:
        print(line)
    send_toast("Flashcard scheduled tasks need attention", found[0] + (f" (+{len(found) - 1} more, see logs/tasks/)" if len(found) > 1 else ""),
               ok=False, log=print)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())