"""scripts/deck_health_check.py repairs what a script can repair before it reports, and asks the model only about the
lessons that have a defect."""
import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from flashcards.cardedit import render
from flashcards.courses import DEFAULT_COURSE_ID
from flashcards.extractor import VocabItem


@pytest.fixture(scope="module")
def health():
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    sys.path.insert(0, str(scripts))
    spec = importlib.util.spec_from_file_location("deck_health_check_self_repair_under_test", scripts / "deck_health_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stub(monkeypatch, health, *, audio=(), rules=(), dup_audio=(), fixable=()):
    calls = []
    monkeypatch.setattr(health, "check_missing_audio", lambda notes: list(audio))
    monkeypatch.setattr(health, "check_rule_section_duplicates", lambda notes: list(rules))
    monkeypatch.setattr(health, "check_duplicate_audio", lambda: list(dup_audio))
    monkeypatch.setattr(health, "check_card_quality", lambda notes: ([], [], set(fixable)))
    monkeypatch.setattr(health, "_run_repair", lambda *a: calls.append(a))
    monkeypatch.setattr(health, "_collect_course_notes", lambda: (["reread"], {}))
    return calls


def test_a_clean_deck_runs_no_repair_and_is_not_read_again(health, monkeypatch):
    calls = _stub(monkeypatch, health)
    notes = ["n"]
    assert health._self_repair(notes) is notes and calls == []


def test_each_defect_gets_its_own_repair_and_the_model_only_the_lessons_that_have_one(health, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    calls = _stub(monkeypatch, health, audio=["a"], rules=["r"], dup_audio=["d"], fixable={"vidB", "vidA"})
    assert health._self_repair(["old"]) == ["reread"]
    assert calls == [("fill_missing_audio.py", "--apply"), ("dedupe_rule_sections.py", "--apply"), ("dedupe_audio.py", "--apply"),
                     ("audit_cards.py", "--apply", "--lesson", "vidA"), ("audit_cards.py", "--apply", "--lesson", "vidB")]


def test_without_a_model_key_no_lesson_is_audited(health, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    calls = _stub(monkeypatch, health, audio=["a"], fixable={"vidA"})
    health._self_repair(["old"])
    assert calls == [("fill_missing_audio.py", "--apply")]


def _vocab_note(term, tags, note_id):
    back = render(VocabItem(term=term, meaning="تبيّن", category="vocabulary", example=f"It {term} well."), "", [])
    return {"noteId": note_id, "tags": [DEFAULT_COURSE_ID, "vocabulary", *tags], "fields": {"Front": {"value": term}, "Back": {"value": back}}}


def test_an_inflected_term_marks_its_lesson_fixable_and_a_card_without_a_lesson_marks_none(health):
    problems, _, fixable = health.check_card_quality([_vocab_note("turned out", ["vid_abc123"], 1)])
    assert len(problems) == 1 and fixable == {"abc123"}
    problems, _, fixable = health.check_card_quality([_vocab_note("turned out", [], 2)])
    assert len(problems) == 1 and fixable == set()


def test_a_repair_script_runs_from_the_project_root_and_a_failing_one_does_not_raise(health, monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(cmd=cmd, kw=kw)
        return SimpleNamespace(stdout="Filled 0 of 1.", stderr="", returncode=1)

    monkeypatch.setattr(health.subprocess, "run", fake_run)
    health._run_repair("fill_missing_audio.py", "--apply")
    assert seen["cmd"][-2:] == [os.path.join(health._ROOT, "scripts", "fill_missing_audio.py"), "--apply"]
    assert seen["kw"]["cwd"] == health._ROOT and seen["kw"]["timeout"] == health._REPAIR_TIMEOUT_SECONDS


def test_a_crash_and_an_unreachable_anki_exit_2_with_their_own_toast(health, monkeypatch):
    real_run, toasts = health._run, []
    monkeypatch.setattr(health, "_send_result_notification", lambda lines, title="issues": toasts.append((title, lines)))
    monkeypatch.setattr(health, "_is_anki_reachable", lambda: True)
    monkeypatch.setattr(sys, "argv", ["deck_health_check.py", "--notify"])

    def boom():
        raise RuntimeError("collection is not available")

    monkeypatch.setattr(health, "_run", boom)
    assert health.main() == 2
    assert toasts == [(health._COULD_NOT_RUN, ["RuntimeError: collection is not available"])]

    toasts.clear()

    def no_anki():
        raise health.AnkiConnectError("no anki")

    monkeypatch.setattr(health, "_run", real_run)
    monkeypatch.setattr(health, "ensure_anki_running", no_anki)
    assert health.main() == 2
    assert toasts == [(health._COULD_NOT_RUN, ["Anki unreachable: no anki"])]

