"""Creates (or re-creates) every Scheduled Task in src/flashcards/tasks.py with the same settings, so they can be rebuilt
identically on any machine and never differ from each other:

  * runs as the logged-on user (AnkiConnect and toast notifications need the desktop session), no admin rights;
  * starts on battery and is never stopped by going on battery;
  * runs as soon as possible after a missed start (the laptop was off);
  * Python runs with -B, so no __pycache__ folders appear in the project;
  * the time is a LOCAL wall-clock time (a start time stored WITH a UTC offset is pinned to that offset and moves an hour
    whenever daylight saving changes).

    python scripts/register_tasks.py
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flashcards.tasks import TASKS, Task  # noqa: E402


def _q(text: str) -> str:
    return text.replace("'", "''")


def register_command(task: Task, root: Path, pythonw: str) -> str:
    """The PowerShell that registers one task (replacing any task of the same name)."""
    argument = f"-B scripts\\{task.script}" + (f" {task.args}" if task.args else "")
    if task.schedule == "logon_repeat":
        # at logon, and again every N minutes from now on (so a listener that died mid-session is found within N minutes)
        triggers = (
            "$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
            f"$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes {task.every_minutes}) "
            "-RepetitionDuration (New-TimeSpan -Days 3650); "
            "$t2.StartBoundary = (Get-Date).ToString('s'); $t = @($t1, $t2); "
        )
        limit = " -ExecutionTimeLimit (New-TimeSpan -Minutes 5)"   # one pass takes about a minute at most; never pile up
    else:
        if task.schedule == "daily":
            trigger = f"New-ScheduledTaskTrigger -Daily -At '{task.at}'"
        else:
            trigger = f"New-ScheduledTaskTrigger -Weekly -DaysOfWeek {task.day} -At '{task.at}'"
        # no UTC offset in the start time: with one, Task Scheduler pins the task to that offset and it drifts an hour with daylight saving
        triggers = f"$t = {trigger}; $t.StartBoundary = (Get-Date '{task.at}').ToString('s'); "
        limit = ""
    return (
        f"$a = New-ScheduledTaskAction -Execute '{_q(pythonw)}' -Argument '{_q(argument)}' -WorkingDirectory '{_q(str(root))}'; "
        + triggers +
        f"$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable{limit}; "
        "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited; "
        f"Register-ScheduledTask -TaskName '{task.name}' -Action $a -Trigger $t -Settings $s -Principal $p -Force | Out-Null"
    )


def main() -> int:
    venv = ROOT / ".venv" / "Scripts" / "pythonw.exe"   # the project's own interpreter when it exists
    pythonw = str(venv if venv.exists() else Path(sys.executable).with_name("pythonw.exe"))
    failed = 0
    for task in TASKS:
        proc = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", register_command(task, ROOT, pythonw)],
                              capture_output=True, text=True)
        if proc.returncode == 0:
            print(f"ok      {task.name}  ({task.schedule} {task.day or ('every %d min' % task.every_minutes if task.every_minutes else task.at)})")
        else:
            failed += 1
            print(f"FAILED  {task.name}: {proc.stderr.strip()[:300]}")
    listed = subprocess.run(["powershell", "-NoProfile", "-Command", "(Get-ScheduledTask -TaskName 'Flashcard*').TaskName"],
                            capture_output=True, text=True).stdout.split()
    for name in sorted(set(listed) - {t.name for t in TASKS}):
        print(f"note    {name} is registered but not in src/flashcards/tasks.py (left alone)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())