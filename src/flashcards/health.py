"""Hourly self-maintenance, as on Life Compass: look, repair, and only then tell the person about what is still wrong, once
(a Windows notification). scripts/health_check.py runs it; the status page shows what is open."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from .config import PROJECT_ROOT
from .listener_guard import OK_OUTCOMES, ensure_listener
from .notify import send_toast
from .tasks import TASKS

STATE_PATH = PROJECT_ROOT / "data" / "health_state.json"
OWN_TASK = "FlashcardHealthCheck"
MIN_FREE_GB, MAX_ALERTS_PER_DAY, PERSIST_MINUTES = 2, 3, 15
MODEL_FAILURES, MODELS_DOWN_MINUTES = 2, 12 * 60      # as on Life Compass


def _state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def open_texts() -> list[str]:
    return [i["text"] for i in _state().get("issues", {}).values()]


def apply_policy(state: dict, issues: list, now: float, send) -> dict:
    """issues = [(key, text, minutes it must last before the person is told)]. One message, once per problem, a few a day."""
    known = state.setdefault("issues", {})
    for key in [k for k in known if k not in {i[0] for i in issues}]:
        del known[key]
    for key, text, _ in issues:
        known.setdefault(key, {"first_seen": now, "alerted_at": None})["text"] = text
    ready = [(k, t) for k, t, wait in issues if known[k]["alerted_at"] is None and now - known[k]["first_seen"] >= wait * 60]
    sent, today = state.setdefault("alerts", {}), datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    if sent.get("date") != today:
        sent.update(date=today, count=0)
    if ready and sent["count"] < MAX_ALERTS_PER_DAY:
        send("\n".join(t for _, t in ready))
        for key, _ in ready:
            known[key]["alerted_at"] = now
        sent["count"] += 1
    return state


def _powershell(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True,
                          errors="replace", timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def check_listener() -> list:
    if ensure_listener(log=print) in OK_OUTCOMES:
        return []
    return [("listener_down", "The listener does not answer and could not be started", PERSIST_MINUTES)]


def _task_state(name: str) -> str:
    r = _powershell(f"(Get-ScheduledTask -TaskName '{name}' -ErrorAction Stop).State")
    return r.stdout.strip() if r.returncode == 0 else ""


def _register(task) -> None:
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    from register_tasks import register_command
    venv = PROJECT_ROOT / ".venv" / "Scripts" / "pythonw.exe"
    pythonw = str(venv if venv.exists() else Path(sys.executable).with_name("pythonw.exe"))
    _powershell(register_command(task, PROJECT_ROOT, pythonw))


def _broken(name: str) -> bool:
    """True when the task's program or working folder is no longer on disk."""
    r = _powershell(f"$a = (Get-ScheduledTask -TaskName '{name}' -ErrorAction Stop).Actions[0]; $a.Execute; $a.WorkingDirectory")
    paths = [p.strip().strip('"') for p in r.stdout.splitlines() if p.strip()] if r.returncode == 0 else []
    return any(Path(p).is_absolute() and not Path(p).exists() for p in paths)


def check_tasks() -> list:
    issues = []
    for task in TASKS:
        state = _task_state(task.name)
        if state == "" or _broken(task.name):
            print(f"registering {task.name}")
            _register(task)
            state = _task_state(task.name)
        if state == "Disabled":
            print(f"enabling {task.name}")
            _powershell(f"Enable-ScheduledTask -TaskName '{task.name}' | Out-Null")
            state = _task_state(task.name)
        if state in ("", "Disabled"):
            issues.append((f"task:{task.name}", f"Task {task.name} is not running and could not be repaired", PERSIST_MINUTES))
        elif task.name != OWN_TASK:
            r = _powershell(f"(Get-ScheduledTaskInfo -TaskName '{task.name}').LastTaskResult")
            code = r.stdout.strip()
            if code.isdigit() and int(code) not in (*task.ok_results, 267008, 267009, 267011, 267014, 2147946720):
                issues.append((f"task-result:{task.name}", f"Task {task.name} failed on its last run (code {code})", PERSIST_MINUTES))
    return issues


def check_disk() -> list:
    if shutil.disk_usage(PROJECT_ROOT).free / 1e9 < MIN_FREE_GB:
        return [("disk_low", "The drive is running out of free space", 0)]
    return []


def check_keys() -> list:
    """Only a clear rejection by Google counts; no answer proves nothing. Listing models spends no generation quota."""
    import requests

    from . import models
    issues = []
    for n, key in enumerate(models._keys(), 1):
        try:
            r = requests.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", headers={"x-goog-api-key": key}, timeout=15)
        except requests.RequestException:
            continue
        if r.status_code in (400, 401, 403) and any(w in r.text for w in ("API key", "API_KEY", "PERMISSION_DENIED", "leaked", "expired")):
            issues.append((f"key_dead:{models._key_id(key)}", f"Gemini key number {n} is rejected by Google", PERSIST_MINUTES))
    return issues


def check_models() -> list:
    """The last requests all failed with no answer in between (a quota limit or a network failure never counts)."""
    from . import dashboard
    try:
        lines = dashboard.LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    failures = 0
    for line in reversed(lines):
        try:
            kind = json.loads(line)["kind"]
        except (ValueError, KeyError, TypeError):
            continue
        if kind in ("run", "net", "quota"):
            continue
        if kind in ("ok", "cut"):
            break
        failures += 1
    if failures >= MODEL_FAILURES:
        return [("models_down", "Every Gemini model is failing (not because of quota)", MODELS_DOWN_MINUTES)]
    return []


def check_database() -> list:
    from . import archive
    if not archive.DB_PATH.exists():
        return []
    try:
        with closing(sqlite3.connect(archive.DB_PATH.as_uri() + "?mode=ro", uri=True, timeout=30)) as con:
            if con.execute("PRAGMA quick_check").fetchone()[0] == "ok":
                return []
    except sqlite3.OperationalError:
        return [("db_unreadable", "The database cannot be opened for checking", PERSIST_MINUTES)]
    except sqlite3.DatabaseError:
        pass
    return [("db_integrity", "The database has a problem (integrity check failed)", 0)]


def run(now: float | None = None, send=None) -> dict:
    now = time.time() if now is None else now
    issues = []
    for check in (check_listener, check_tasks, check_disk, check_keys, check_models, check_database):
        try:
            issues += check()
        except Exception as e:  # noqa: BLE001 - one broken check must not hide the others
            print(f"{check.__name__} could not run: {type(e).__name__}: {e}")
    send = send or (lambda text: send_toast("Flashcard pipeline", text, ok=False, log=print))
    state = apply_policy(_state(), issues, now, send)
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_PATH)
    return state
