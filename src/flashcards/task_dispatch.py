"""Runs the Scheduled Tasks that Windows skipped.

Windows' own "start when available" catch-up is not dependable on a laptop that sleeps: a whole day of daily tasks can be missed although
the PC was awake for hours (on the days before and after, the catch-up worked). The listener guard runs every 5 minutes whenever the PC
is awake, so it asks this module on every pass: has a task's latest scheduled time gone by without a run? Those tasks are started now,
once per missed time. The tasks themselves are unchanged and idempotent for a day.

Two precautions keep it from doubling Windows's own catch-up (about 6 minutes after a wake) or from starting a task that is about to start
by itself: nothing is started until the PC has been awake for SETTLE, and a missed time must be MIN_LATE old. The state file remembers, per
task, the scheduled time already dealt with, so the (slow) PowerShell query is only made when some task has a new scheduled time.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from .config import PROJECT_ROOT
from .tasks import TASKS, last_boundary, overdue

STATE_PATH = PROJECT_ROOT / "data" / ".guard_state.json"
AWAKE_GAP = timedelta(minutes=12)   # the guard ticks every 5 minutes: a longer silence means the PC slept in between
SETTLE = timedelta(minutes=12)      # awake this long before anything is started: Windows's own catch-up gets the first chance
MIN_LATE = timedelta(minutes=10)    # a missed time must be this old: a task due "just now" is about to start by itself

_READ_PS = ("Get-ScheduledTask -TaskName 'Flashcard*' | ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "
            "[pscustomobject]@{ Name = $_.TaskName; LastRun = $i.LastRunTime.ToString('s'); Result = $i.LastTaskResult } } | ConvertTo-Json -Compress")


def read_infos() -> dict[str, dict]:
    """{task name: {"last_run": datetime or None, "result": exit code}} for every registered Flashcard task."""
    out = subprocess.run(["powershell", "-NoProfile", "-Command", _READ_PS], capture_output=True, text=True,
                         creationflags=subprocess.CREATE_NO_WINDOW).stdout.strip()
    rows = json.loads(out) if out else []
    rows = [rows] if isinstance(rows, dict) else rows
    infos = {}
    for row in rows:
        last = datetime.fromisoformat(row["LastRun"])
        infos[row["Name"]] = {"last_run": None if last.year < 2000 else last, "result": int(row["Result"])}
    return infos


def start_task(name: str) -> None:
    """Starts a registered task now, exactly as the scheduler would (same account, same settings). `name` comes from tasks.TASKS."""
    subprocess.run(["powershell", "-NoProfile", "-Command", f"Start-ScheduledTask -TaskName '{name}'"],
                   capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _when(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass   # best effort: without the file the next pass just starts counting the awake time again


def dispatch_overdue(now: datetime | None = None, *, read=None, start=None, state_path: Path | None = None) -> list[str]:
    """One pass: starts every task that is overdue and settled by the rules above; returns the names it started."""
    now = now or datetime.now()
    read, start = read or read_infos, start or start_task
    path = state_path or STATE_PATH
    state = _load(path)
    last_tick, since = _when(state.get("last_tick")), _when(state.get("awake_since"))
    if last_tick is None or since is None or now - last_tick > AWAKE_GAP:
        since = now
    state["last_tick"], state["awake_since"] = _iso(now), _iso(since)
    settled = state.setdefault("settled", {})
    started: list[str] = []
    if now - since >= SETTLE:
        pending = [t for t in TASKS if last_boundary(t, now) is not None and settled.get(t.name) != _iso(last_boundary(t, now))]
        if pending:
            infos = read()
            late = {t.name for t in overdue(infos, now)}
            for task in pending:
                boundary = last_boundary(task, now)
                if task.name not in late:
                    settled[task.name] = _iso(boundary)     # it ran for this time (or is running, or is not registered)
                elif now - boundary >= MIN_LATE:
                    start(task.name)
                    settled[task.name] = _iso(boundary)
                    started.append(task.name)
    _save(path, state)
    return started
