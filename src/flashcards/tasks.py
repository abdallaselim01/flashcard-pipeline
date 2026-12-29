"""The Windows Scheduled Tasks this project runs, in one place.

scripts/register_tasks.py creates them from this table (same settings every time) and scripts/task_watch.py checks them against
it. Times are LOCAL wall-clock times: a trigger stored with a fixed UTC offset (as the first registrations were) drifts by an hour
whenever daylight saving changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

NOT_RUN_YET = 267011   # Task Scheduler's "the task has not run yet"
RUNNING = 267009       # ... and "the task is running now"


@dataclass(frozen=True)
class Task:
    name: str
    script: str                     # a file in scripts/
    args: str = ""
    schedule: str = "daily"         # "daily", "weekly", or "logon_repeat" (at logon, then every `every_minutes`)
    at: str = "09:00"               # local time, HH:MM
    day: str = ""                   # weekly only: Sunday, Friday ...
    every_minutes: int = 0          # logon_repeat only
    ok_results: tuple = (0,)        # exit codes that are not a failure

    @property
    def period_days(self) -> int:
        return 7 if self.schedule == "weekly" else 1


TASKS = (
    Task("FlashcardCycleReviewReminder", "cycle_review_reminder.py", at="09:00"),
    Task("FlashcardProcessVoiceNotes", "process_voice_notes.py", at="09:00"),
    Task("FlashcardWeeklyVoicePrompt", "weekly_voice_prompt.py", schedule="weekly", day="Friday", at="17:00"),
    # exit code 1 = "card problems found": the script reports those itself (toast), it is not a failed run
    Task("FlashcardDeckHealthCheck", "deck_health_check.py", "--notify", at="10:00", ok_results=(0, 1)),
    Task("FlashcardScheduledBackup", "scheduled_backup.py", schedule="weekly", day="Sunday", at="10:15"),
    # yt-dlp on every run; every other library once a week when a stable release at least 3 days old exists; exit code 75 = a lesson held the run lock (tomorrow's run tries again)
    Task("FlashcardUpdateLibs", "update_libs.py", at="10:45", ok_results=(0, 75)),
    # exit code 1 = "found a problem and said so"
    Task("FlashcardTaskWatch", "task_watch.py", at="12:00", ok_results=(0, 1)),
    # keeps the bookmarklet's local server alive: silent while it answers; exit code 1 = it does not (task_watch reports that daily)
    # hourly self-maintenance: repairs the listener and the tasks, notifies only about what is still wrong
    Task("FlashcardHealthCheck", "health_check.py", schedule="logon_repeat", every_minutes=60),
    Task("FlashcardListenerGuard", "listener_guard.py", schedule="logon_repeat", every_minutes=5),
)


def problems(infos: dict[str, dict], now: datetime) -> list[str]:
    """What is wrong with the scheduled tasks, one line each. `infos` maps a task name to {"last_run": datetime or None,
    "result": exit code}; a task missing from it is not registered."""
    found = []
    for task in TASKS:
        info = infos.get(task.name)
        if info is None:
            found.append(f"{task.name} is not registered (run scripts/register_tasks.py).")
            continue
        result, last = info["result"], info["last_run"]
        if result not in task.ok_results and result not in (NOT_RUN_YET, RUNNING):
            when = f" on {last:%d %b %H:%M}" if last else ""
            found.append(f"{task.name} failed (exit code {result}){when}.")
        elif last is not None and now - last > timedelta(days=task.period_days + 1):
            found.append(f"{task.name} has not run since {last:%d %b %H:%M}.")
    return found


_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def last_boundary(task: Task, now: datetime) -> datetime | None:
    """The most recent moment (at or before `now`) the task was scheduled to start. None for a task with no fixed time (the guard)."""
    if task.schedule not in ("daily", "weekly"):
        return None
    hour, minute = (int(x) for x in task.at.split(":"))
    boundary = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if task.schedule == "daily":
        return boundary if boundary <= now else boundary - timedelta(days=1)
    boundary -= timedelta(days=(now.weekday() - _WEEKDAYS.index(task.day)) % 7)
    return boundary if boundary <= now else boundary - timedelta(days=7)


def overdue(infos: dict[str, dict], now: datetime) -> list[Task]:
    """Tasks whose latest scheduled time has passed without a run since: Windows skipped them (the PC slept through the time and its
    own catch-up did not fire). A task that is running now, never ran yet (just registered) or is not registered is not overdue."""
    late = []
    for task in TASKS:
        boundary, info = last_boundary(task, now), infos.get(task.name)
        if boundary is None or info is None or info["result"] == RUNNING or info["last_run"] is None:
            continue
        if info["last_run"] < boundary:
            late.append(task)
    return late
