"""Scheduled task (at logon and every 5 minutes): makes sure the listener -- the bookmarklet's local server -- is running, and starts
any Scheduled Task that Windows skipped (src/flashcards/task_dispatch.py).

Silent when all is well (so logs/tasks/listener_guard.log only grows when something happened). Exit code 0 = the listener answers
(already, or after being started); 1 = it does not, and task_watch.py then reports the task as failed at its daily check. Starting a
skipped task never changes the exit code.
The logic lives in src/flashcards/listener_guard.py and src/flashcards/task_dispatch.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from flashcards.listener_guard import FAILED, OK_OUTCOMES, STARTED, ensure_listener, port_answers  # noqa: E402
from flashcards.task_dispatch import dispatch_overdue  # noqa: E402
from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

_logging = False


def _enable_log() -> None:
    """Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead. Done only when there is
    something to say, because the call writes a header line and the common case must leave NO trace in the log."""
    global _logging
    if not _logging:
        _logging = True
        log_to_file_when_silent(__file__)
        sys.stdout.reconfigure(encoding="utf-8")


def dispatch() -> None:
    """Starts the tasks Windows skipped. It must never get in the way of the listener check, so any failure is only reported."""
    try:
        started = dispatch_overdue()
    except Exception as error:  # noqa: BLE001
        _enable_log()
        print(f"Could not check for skipped scheduled tasks: {error}")
        return
    for name in started:
        _enable_log()
        print(f"{name} was skipped by Windows (its scheduled time passed with no run): started it now.")


dispatch()

# The common case -- the listener answers -- must leave NO trace at all, so the cheap check comes first.
if port_answers():
    raise SystemExit(0)

_enable_log()

from flashcards.notify import send_toast  # noqa: E402


def main() -> int:
    outcome = ensure_listener(log=print)
    if outcome == STARTED:
        send_toast("Flashcard listener restarted", "It was not running; the bookmarklet works again.", ok=True, log=print)
    elif outcome == FAILED:
        send_toast("Flashcard listener could not be started", "See listener.log in the project folder.", ok=False, log=print)
    return 0 if outcome in OK_OUTCOMES else 1


if __name__ == "__main__":
    raise SystemExit(main())
