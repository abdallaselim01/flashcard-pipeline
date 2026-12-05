"""scripts/cycle_review_reminder.py: a saved reminder is only sent while its cycle's cards are in Anki."""
import importlib.util
from pathlib import Path

import pytest

from flashcards.courses import get_course

DUE = {"cycle_no": 1, "reminder_no": 1, "of": 5}


@pytest.fixture
def reminder(monkeypatch):
    path = Path(__file__).resolve().parent.parent / "scripts" / "cycle_review_reminder.py"
    spec = importlib.util.spec_from_file_location("cycle_review_reminder_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    course = get_course("example_course")
    sent, recorded = [], []
    monkeypatch.setattr(mod, "COURSES", {course.id: course})
    monkeypatch.setattr(mod.review_state, "due_reminder", lambda *a: DUE)
    monkeypatch.setattr(mod.review_state, "reminder_message", lambda due: ("title", "body"))
    monkeypatch.setattr(mod.review_state, "record_reminder", lambda *a: recorded.append(a))
    monkeypatch.setattr(mod, "ensure_anki_running", lambda **k: None)
    monkeypatch.setattr(mod, "send_toast", lambda title, body, **k: sent.append(title))
    return mod, sent, recorded


def test_a_cycle_that_is_no_longer_in_anki_gets_no_reminder(reminder, monkeypatch):
    mod, sent, recorded = reminder
    monkeypatch.setattr(mod.review, "cycle_in_anki", lambda course, cycle_no: False)
    assert mod.main() == 0 and sent == [] and recorded == []


def test_a_cycle_that_is_in_anki_gets_its_reminder(reminder, monkeypatch):
    mod, sent, recorded = reminder
    monkeypatch.setattr(mod.review, "cycle_in_anki", lambda course, cycle_no: True)
    assert mod.main() == 0 and sent == ["title"] and len(recorded) == 1