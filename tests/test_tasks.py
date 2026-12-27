"""tasks.py, register_tasks.py, task_watch.py, the yt-dlp lane of update_libs.py: the scheduled-task table, its registration commands, the watch's
verdicts and the yt-dlp update."""
import importlib.util
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from flashcards.tasks import NOT_RUN_YET, TASKS, problems

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 11, 20, 12, 0)


def _script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _healthy():
    return {t.name: {"last_run": datetime(2026, 11, 20, 9, 0), "result": 0} for t in TASKS}


def test_the_table_names_real_scripts_once_each():
    assert len({t.name for t in TASKS}) == len(TASKS)
    assert all((ROOT / "scripts" / t.script).exists() for t in TASKS)


def test_healthy_tasks_raise_nothing():
    assert problems(_healthy(), NOW) == []


def test_a_failed_a_missing_and_an_overdue_task_are_each_named():
    infos = _healthy()
    infos["FlashcardWeeklyVoicePrompt"] = {"last_run": datetime(2026, 11, 13, 17, 0), "result": 1}   # failed: Anki was closed
    del infos["FlashcardScheduledBackup"]
    infos["FlashcardCycleReviewReminder"]["last_run"] = datetime(2026, 11, 10, 9, 0)                 # nothing for 10 days
    found = problems(infos, NOW)
    assert len(found) == 3
    assert any("FlashcardWeeklyVoicePrompt failed (exit code 1)" in f for f in found)
    assert any("FlashcardScheduledBackup is not registered" in f for f in found)
    assert any("FlashcardCycleReviewReminder has not run since" in f for f in found)


def test_exit_code_1_is_fine_where_a_task_reports_its_own_findings_and_not_run_yet_is_no_failure():
    infos = _healthy()
    infos["FlashcardDeckHealthCheck"]["result"] = 1
    infos["FlashcardUpdateLibs"] = {"last_run": None, "result": NOT_RUN_YET}
    assert problems(infos, NOW) == []


def test_every_registration_uses_local_time_battery_safe_settings_and_catches_up_after_a_missed_start():
    register = _script("register_tasks")
    for task in TASKS:
        ps = register.register_command(task, ROOT, r"C:\Python\pythonw.exe")
        assert "-AllowStartIfOnBatteries" in ps and "-DontStopIfGoingOnBatteries" in ps and "-StartWhenAvailable" in ps
        assert f"scripts\\{task.script}" in ps
        assert f"-Argument '-B scripts\\{task.script}" in ps       # no __pycache__ written into the project
        assert "-LogonType Interactive" in ps and "-RunLevel Limited" in ps
        if task.schedule == "logon_repeat":
            continue                                              # its triggers are checked in the next test
        assert f"-At '{task.at}'" in ps
        assert f"$t.StartBoundary = (Get-Date '{task.at}').ToString('s')" in ps   # the local wall-clock time, no pinned UTC offset
        assert ("-Daily" in ps) == (task.schedule == "daily") and (f"-DaysOfWeek {task.day}" in ps) == (task.schedule == "weekly")


def test_the_listener_guard_runs_at_logon_and_every_few_minutes_and_never_piles_up():
    guard = next(t for t in TASKS if t.name == "FlashcardListenerGuard")
    assert guard.schedule == "logon_repeat" and guard.every_minutes == 5 and guard.period_days == 1
    ps = _script("register_tasks").register_command(guard, ROOT, r"C:\Python\pythonw.exe")
    assert "New-ScheduledTaskTrigger -AtLogOn" in ps                                  # at logon ...
    assert "-RepetitionInterval (New-TimeSpan -Minutes 5)" in ps                       # ... and every 5 minutes after that
    assert "$t = @($t1, $t2)" in ps and "-Trigger $t" in ps
    assert "-ExecutionTimeLimit (New-TimeSpan -Minutes 5)" in ps                       # one pass at a time, never a pile-up
    assert "Get-Date '" not in ps                                                      # no fixed wall-clock time: it is relative to now


def test_a_guard_that_failed_is_named_by_the_watch():
    infos = _healthy()
    infos["FlashcardListenerGuard"] = {"last_run": datetime(2026, 11, 20, 11, 55), "result": 1}   # the listener would not come up
    assert any("FlashcardListenerGuard failed (exit code 1)" in f for f in problems(infos, NOW))


def test_the_ytdlp_update_reports_both_versions_and_whether_pip_worked():
    update = _script("update_libs")
    answers = iter([SimpleNamespace(stdout="2026.8.19\n", returncode=0), SimpleNamespace(stdout="", returncode=0),
                    SimpleNamespace(stdout="2026.11.10\n", returncode=0)])
    before, after, done = update.upgrade_urgent(runner=lambda *a, **k: next(answers))
    assert (before, after, done.returncode) == ("2026.8.19", "2026.11.10", 0)

def _runner(answers):
    """A fake subprocess.run: answers each call in order and remembers the commands."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return next(answers)
    return run, calls


def test_a_ytdlp_that_imports_and_answers_version_is_accepted():
    update = _script("update_libs")
    ok = SimpleNamespace(stdout="2026.11.20\n", returncode=0)
    run, calls = _runner(iter([ok, ok]))
    assert update.works(runner=run) is True
    assert any("yt_dlp" in " ".join(map(str, c)) for c in calls)


def test_a_ytdlp_that_fails_to_import_or_to_answer_is_rejected():
    update = _script("update_libs")
    ok, bad = SimpleNamespace(stdout="1\n", returncode=0), SimpleNamespace(stdout="", returncode=1)
    assert update.works(runner=_runner(iter([bad, ok]))[0]) is False        # import fails
    assert update.works(runner=_runner(iter([ok, bad]))[0]) is False        # --version fails
    assert update.works(runner=_runner(iter([ok, SimpleNamespace(stdout="  \n", returncode=0)]))[0]) is False   # answers nothing


def test_rolling_back_reinstalls_the_old_version_and_reports_whether_it_works_again():
    update = _script("update_libs")
    ok = SimpleNamespace(stdout="2026.8.19\n", returncode=0)
    run, calls = _runner(iter([SimpleNamespace(stdout="", returncode=0), ok, ok]))   # pip install, then the two checks
    assert update.roll_back_urgent("2026.8.19", runner=run) is True
    assert "yt-dlp==2026.8.19" in calls[0]

def test_pip_is_installed_and_declared_because_the_ytdlp_update_runs_it():
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert importlib.util.find_spec("pip") is not None
    assert '"pip>=' in (root / "pyproject.toml").read_text(encoding="utf-8")
