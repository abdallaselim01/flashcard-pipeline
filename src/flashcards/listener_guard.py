"""Keeps the listener (the bookmarklet's local server) alive.

Why it exists: the listener is restarted by run_listener_supervised.bat, and that supervisor was started once, at logon, by the
Startup shortcut. Nothing watched the supervisor itself: if it died (a process started from another app dies with that app), the
bookmarklet failed silently until the next logon. The guard is a Scheduled Task (at logon and every few minutes, see tasks.py) that
asks one question -- is anything answering on the listener port? -- and, if not, starts the supervisor the same way the Startup
shortcut does. It is idempotent: a healthy listener means it does nothing and prints nothing (so its log does not grow).

  healthy         the port answers                                        -> nothing to do
  started         the port was dead, no supervisor existed, one was started and the port answers again
  supervised_down a supervisor is alive but the port stays dead (the listener crashes at start, e.g. a syntax error mid-edit):
                  starting a second supervisor would not help -- it is reported, not "fixed"
  failed          a supervisor was started but the port never answered
"""
from __future__ import annotations

import socket
import subprocess
import time
from pathlib import Path

from .config import LISTENER_HOST, LISTENER_PORT, PROJECT_ROOT

SUPERVISOR_BAT = "run_listener_supervised.bat"
SILENT_LAUNCHER = "start_listener_silent.vbs"   # runs the supervisor with no console window

HEALTHY, STARTED, SUPERVISED_DOWN, FAILED = "healthy", "started", "supervised_down", "failed"
OK_OUTCOMES = (HEALTHY, STARTED)


def port_answers(host: str = LISTENER_HOST, port: int = LISTENER_PORT, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def supervisor_running() -> bool:
    """True when a cmd.exe is running run_listener_supervised.bat (found by its command line)."""
    ps = ("(Get-CimInstance Win32_Process -Filter \"Name='cmd.exe'\" | "
          f"Where-Object {{ $_.CommandLine -like '*{SUPERVISOR_BAT}*' }} | Measure-Object).Count")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    return out.isdigit() and int(out) > 0


def start_supervisor(root: Path = PROJECT_ROOT) -> None:
    """Starts the supervisor the way that survives its starter: through explorer.exe, so the new process belongs to the user's
    desktop shell and not to the process (a scheduled task, another app) that asked for it. A child of the guard itself would end
    with the task's job."""
    subprocess.Popen(["explorer.exe", str(root / SILENT_LAUNCHER)], creationflags=subprocess.CREATE_NO_WINDOW)


def ensure_listener(*, answers=port_answers, supervised=supervisor_running, start=start_supervisor, sleep=time.sleep,
                    log=print, settle_seconds: float = 10.0, wait_seconds: float = 45.0, poll_seconds: float = 2.0) -> str:
    """One pass of the guard. All side effects are parameters, so the decision logic is testable without a machine."""
    if answers():
        return HEALTHY
    # A listener that is merely restarting (it restarts itself after every code change, and the supervisor waits 3 s) is not
    # a dead one: give it a moment before deciding.
    sleep(settle_seconds)
    if answers():
        return HEALTHY
    if supervised():
        log(f"The supervisor is running but nothing answers on port {LISTENER_PORT}: the listener keeps failing to start "
            "(see listener.log). Not starting a second supervisor.")
        return SUPERVISED_DOWN
    log(f"Nothing answers on port {LISTENER_PORT} and no supervisor is running: starting {SILENT_LAUNCHER} ...")
    start()
    waited = 0.0
    while waited < wait_seconds:
        sleep(poll_seconds)
        waited += poll_seconds
        if answers():
            log(f"The listener answers again after about {int(waited)} s.")
            return STARTED
    log(f"The supervisor was started but port {LISTENER_PORT} still does not answer after {int(wait_seconds)} s (see listener.log).")
    return FAILED
