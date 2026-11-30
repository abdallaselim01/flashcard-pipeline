"""flashcards.tasklog: a silent (pythonw) scheduled run prints to its own rotated log file; a console run is untouched."""
import sys

from flashcards import tasklog


def test_silent_run_writes_to_its_own_log(monkeypatch):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    tasklog.log_to_file_when_silent("C:/x/scripts/my_task.py")
    handle = sys.stdout
    print("hello from the task")
    handle.close()
    text = (tasklog.LOG_DIR / "my_task.log").read_text(encoding="utf-8")
    assert "hello from the task" in text and "=====" in text
    assert sys.stderr is handle


def test_console_run_is_left_alone(monkeypatch):
    before = (sys.stdout, sys.stderr)
    tasklog.log_to_file_when_silent("C:/x/scripts/my_task.py")
    assert (sys.stdout, sys.stderr) == before
    assert not tasklog.LOG_DIR.exists()


def test_a_log_over_the_limit_is_rotated_not_grown(monkeypatch):
    monkeypatch.setattr(tasklog, "MAX_BYTES", 10)
    tasklog.LOG_DIR.mkdir(parents=True)
    (tasklog.LOG_DIR / "my_task.log").write_text("x" * 50, encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    tasklog.log_to_file_when_silent("my_task.py")
    sys.stdout.close()
    assert (tasklog.LOG_DIR / "my_task.old.log").read_text(encoding="utf-8") == "x" * 50
    assert "x" * 50 not in (tasklog.LOG_DIR / "my_task.log").read_text(encoding="utf-8")
