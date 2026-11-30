"""The listener's code watcher never restarts into code that does not load; the fix that follows is picked up."""
import subprocess
import types

import pytest

from flashcards import listener


def _run_returning(returncode, stderr=""):
    return lambda *a, **k: types.SimpleNamespace(returncode=returncode, stderr=stderr, stdout="")


def test_code_that_imports_cleanly_is_no_problem(monkeypatch):
    monkeypatch.setattr(listener.subprocess, "run", _run_returning(0))
    assert listener._code_problem() is None


def test_a_broken_import_is_reported_by_its_last_error_line(monkeypatch):
    stderr = 'Traceback (most recent call last):\n  File "pipeline.py", line 362\n    message=f"x"\nSyntaxError: invalid syntax\n'
    monkeypatch.setattr(listener.subprocess, "run", _run_returning(1, stderr))
    assert listener._code_problem() == "SyntaxError: invalid syntax"


def test_a_check_that_cannot_run_says_nothing(monkeypatch):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired("python", 90)
    monkeypatch.setattr(listener.subprocess, "run", hang)
    assert listener._code_problem() is None


def test_the_check_really_catches_a_syntax_error_and_a_clean_package_passes(tmp_path, monkeypatch):
    """No mocks: the real interpreter imports the real package once, and a copy with a broken module once."""
    assert listener._code_problem() is None
    pkg = tmp_path / "flashcards"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "listener.py").write_text("x = (\n", encoding="utf-8")          # an unclosed parenthesis
    monkeypatch.setattr(listener, "PACKAGE_DIR", pkg)
    assert "SyntaxError" in listener._code_problem()


def test_a_broken_save_is_not_restarted_into_but_the_fix_is(monkeypatch):
    signatures = iter([1.0, 2.0, 2.0, 3.0])        # at start, the broken save, nothing new, the fix
    problems = iter(["SyntaxError: invalid syntax", None])
    calls, sleeps, events = [], [], []
    monkeypatch.setattr(listener, "_code_signature", lambda: next(signatures))
    monkeypatch.setattr(listener, "_code_problem", lambda: next(problems))
    monkeypatch.setattr(listener, "_ev", lambda kind, /, **data: events.append(kind))

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 3:
            pytest.fail("the watcher kept polling after it had restarted")
    monkeypatch.setattr(listener.time, "sleep", fake_sleep)
    listener._watch_for_code_changes(types.SimpleNamespace(shutdown=lambda: calls.append("shutdown")))
    assert calls == ["shutdown"] and events == ["code_change_ignored", "code_change_restart"]
