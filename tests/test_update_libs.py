"""update_libs.py: the weekly library update -- which versions it plans, when it keeps them, and that a failure puts the old ones back."""
import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 22, 10, 45)


def _script():
    spec = importlib.util.spec_from_file_location("update_libs", ROOT / "scripts" / "update_libs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_lock_lists_every_library_normalized_and_sorted_without_the_project_itself():
    update = _script()
    installed = [{"name": "typing_extensions", "version": "4.16.0"}, {"name": "flashcards", "version": "0.1.0"},
                 {"name": "curl_cffi", "version": "0.17.1"}, {"name": "pip", "version": "26.3.1"}]
    assert update.lock_lines(installed) == ["curl-cffi==0.17.1", "pip==26.3.1", "typing-extensions==4.16.0"]


def test_the_plan_is_what_pip_would_install_without_the_project_itself():
    update = _script()
    report = {"install": [{"metadata": {"name": "google_genai", "version": "3.12.0"}}, {"metadata": {"name": "flashcards", "version": "0.1.0"}},
                          {"metadata": {"name": "tenacity", "version": "9.2.1"}}]}
    assert update.plan_from_report(report) == ["google-genai==3.12.0", "tenacity==9.2.1"]
    assert update.plan_from_report({}) == []


def test_a_check_is_due_only_when_the_last_success_is_old_enough():
    update = _script()
    assert update.due({}, NOW)
    assert not update.due({"last_success": (NOW - timedelta(days=2)).isoformat()}, NOW)
    assert update.due({"last_success": (NOW - timedelta(days=6)).isoformat()}, NOW)


def _wire(update, monkeypatch, tmp_path, *, state, wanted, checks_result, pip_code=0, runtime=()):
    monkeypatch.setattr(update, "update_urgent", lambda: 0)
    saved, calls = {}, []
    monkeypatch.setattr(update, "BACKUPS", tmp_path)
    monkeypatch.setattr(update, "read_state", lambda: dict(state))
    monkeypatch.setattr(update, "write_state", lambda s: saved.update(s))
    monkeypatch.setattr(update, "plan", lambda: (wanted, ""))
    monkeypatch.setattr(update, "update_runtime", lambda: list(runtime))
    monkeypatch.setattr(update, "installed", lambda: [{"name": "google-genai", "version": "3.11.0"}])
    monkeypatch.setattr(update, "pip", lambda *a, **k: calls.append(("pip", a)) or SimpleNamespace(returncode=pip_code, stdout="", stderr="boom"))
    monkeypatch.setattr(update, "checks", lambda: checks_result)
    monkeypatch.setattr(update, "roll_back", lambda f: calls.append(("roll_back", f.name)) or True)
    monkeypatch.setattr(update, "write_lock", lambda lines: calls.append(("write_lock", lines)) or True)
    monkeypatch.setattr(update, "commit_lock", lambda note: calls.append(("commit", note)))
    monkeypatch.setattr(update, "restart_listener", lambda: calls.append(("restart",)))
    monkeypatch.setattr(update, "send_toast", lambda *a, **k: calls.append(("toast", a[0])))
    return saved, calls


def test_nothing_happens_when_the_last_success_is_recent(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={"last_success": (NOW - timedelta(days=1)).isoformat()},
                         wanted=["google-genai==3.12.0"], checks_result=(True, ""))
    assert update.main(NOW) == 0 and calls == [] and saved == {}


def test_when_everything_is_current_the_success_is_recorded_and_nothing_is_installed(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=[], checks_result=(True, ""))
    assert update.main(NOW) == 0 and calls == [] and saved["last_result"] == "up to date" and "last_success" in saved


def test_a_failed_check_puts_the_old_versions_back_tells_the_user_and_remembers_the_plan(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=["google-genai==3.12.0"], checks_result=(False, "tests: 1 failed"))
    assert update.main(NOW) == 1
    names = [c[0] for c in calls]
    assert names.count("roll_back") == 1 and "toast" in names and "restart" not in names and "write_lock" not in names
    assert saved["failed_plan"] == update.plan_signature(["google-genai==3.12.0"]) and saved["last_result"] == "rolled back"
    assert (tmp_path / "libs_20261222_104500" / "freeze_before.txt").read_text().strip() == "google-genai==3.11.0"


def test_a_plan_that_failed_before_is_not_tried_again(monkeypatch, tmp_path):
    update = _script()
    wanted = ["google-genai==3.12.0"]
    saved, calls = _wire(update, monkeypatch, tmp_path, state={"failed_plan": update.plan_signature(wanted)}, wanted=wanted,
                         checks_result=(True, ""))
    assert update.main(NOW) == 0 and calls == []


def test_a_pip_failure_is_rolled_back_like_a_failed_check(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=["google-genai==3.12.0"], checks_result=(True, ""), pip_code=1)
    assert update.main(NOW) == 1 and [c[0] for c in calls].count("roll_back") == 1


def test_a_verified_update_rewrites_the_lock_commits_it_and_restarts_the_listener(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={"failed_plan": "old"}, wanted=["google-genai==3.12.0"], checks_result=(True, ""))
    assert update.main(NOW) == 0
    names = [c[0] for c in calls]
    assert names[-3:] == ["write_lock", "commit", "restart"] and "roll_back" not in names
    assert "failed_plan" not in saved and saved["last_result"] == "updated 1"


def test_pip_is_asked_for_stable_releases_at_least_three_days_old_with_the_dependencies_upgraded_too():
    update = _script()
    args = update.pip_install_args("--dry-run")
    assert "--pre" not in args and args[args.index("--uploaded-prior-to") + 1] == "P3D" and "eager" in args and args[-1] == "--dry-run"

def test_a_runtime_only_change_is_verified_and_then_the_listener_restarts(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=[], checks_result=(True, ""), runtime=["python 3.15.3 -> 3.15.4"])
    assert update.main(NOW) == 0
    assert [c[0] for c in calls] == ["restart"] and saved["last_result"] == "runtime python 3.15.3 -> 3.15.4" and "last_success" in saved


def test_a_runtime_change_that_fails_the_checks_is_reported_and_stops_the_run(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=[], checks_result=(False, "tests: 1 failed"), runtime=["uv 0.14.0 -> 0.14.1"])
    assert update.main(NOW) == 1
    assert [c[0] for c in calls] == ["toast"] and "last_success" not in saved and saved["last_result"] == "runtime update failed the checks"


def test_nothing_changed_anywhere_is_still_just_up_to_date(monkeypatch, tmp_path):
    update = _script()
    saved, calls = _wire(update, monkeypatch, tmp_path, state={}, wanted=[], checks_result=(True, ""), runtime=[])
    assert update.main(NOW) == 0 and calls == [] and saved["last_result"] == "up to date"
