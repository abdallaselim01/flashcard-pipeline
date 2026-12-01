"""scripts/fill_missing_audio.py: which cards does it consider to lack audio."""
import importlib.util
from pathlib import Path

import pytest

from flashcards.cardedit import render
from flashcards.extractor import TeacherExample, VocabItem


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "fill_missing_audio.py"
    spec = importlib.util.spec_from_file_location("fill_missing_audio_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _note(front, back, tags=("vocabulary",), note_id=1):
    return {"noteId": note_id, "tags": list(tags), "fields": {"Front": {"value": front}, "Back": {"value": back}}}


def _back(example="", teacher=(), example_tag="", teacher_tags=()):
    item = VocabItem(term="tea", meaning="شاي", example=example, category="vocabulary",
                     teacher_examples=[TeacherExample(sentence=s) for s in teacher])
    return render(item, example_tag, list(teacher_tags))


def test_a_card_whose_front_has_no_sound_lacks_its_term_audio(script):
    m = script.missing_audio(_note("tea", _back()))
    assert m["need_term"] is True and m["examples"] == [] and m["term"] == "tea"


def test_a_card_with_every_audio_is_left_alone(script):
    assert script.missing_audio(_note("tea [sound:t.mp3]", _back())) is None
    full = _back("He drinks tea.", ["Tea is hot."], "[sound:a.mp3]", ["[sound:b.mp3]"])
    assert script.missing_audio(_note("tea [sound:t.mp3]", full)) is None


def test_an_example_without_audio_is_found_by_its_position(script):
    back = _back("He drinks tea.", ["Tea is hot.", "I like tea."], "[sound:a.mp3]", ["", "[sound:c.mp3]"])
    m = script.missing_audio(_note("tea [sound:t.mp3]", back))
    assert m["need_term"] is False and m["examples"] == [(1, "Tea is hot.")]


def test_the_story_example_missing_audio_is_position_zero(script):
    m = script.missing_audio(_note("tea [sound:t.mp3]", _back("He drinks tea.")))
    assert m["examples"] == [(0, "He drinks tea.")]


def test_a_differences_card_is_checked_for_its_term_audio_only(script):
    m = script.missing_audio(_note("faint vs. pass out", _back("x"), tags=("differences",)))
    assert m["need_term"] is True and m["examples"] == []


def test_notes_that_are_not_vocabulary_cards_are_ignored(script):
    assert script.missing_audio(_note("Story: x", "<div>x</div>", tags=("story",))) is None
    assert script.missing_audio(_note("Rule: x", "<div>x</div>", tags=("rule",))) is None


@pytest.fixture(scope="module")
def health():
    import sys

    scripts = Path(__file__).resolve().parent.parent / "scripts"
    sys.path.insert(0, str(scripts))  # the health check imports fill_missing_audio as a sibling script
    spec = importlib.util.spec_from_file_location("deck_health_check_under_test", scripts / "deck_health_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_health_check_reports_every_card_without_audio_and_nothing_else(health):
    notes = [
        _note("tea", _back(), note_id=11),
        _note("coffee [sound:c.mp3]", _back("Ali: one coffee.", example_tag=""), note_id=12),
        _note("wine [sound:w.mp3]", _back(), note_id=13),
    ]
    problems = health.check_missing_audio(notes)
    assert len(problems) == 2
    assert "noteId 11" in problems[0] and "the term" in problems[0]
    assert "noteId 12" in problems[1] and "1 example sentence(s)" in problems[1] and "the term" not in problems[1]
