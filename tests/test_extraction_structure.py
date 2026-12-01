"""An extraction that does not match the lesson's announced structure is rejected, and its cached answer is forgotten."""
from types import SimpleNamespace

from flashcards import extractor, gateway
from flashcards.courses import get_course

COURSE = get_course("example_course")
ANNOUNCED = "\u0648\u0646\u062f\u062e\u0644 \u0639\u0644\u0649 \u0641\u0642\u0631\u0629 \u0627\u0644\u0642\u0635\u0629 \u062b\u0645 \u0641\u0642\u0631\u0629 \u0627\u0644\u0642\u0648\u0627\u0639\u062f \u0648\u0641\u0642\u0631\u0629 \u0627\u0644\u0643\u0644\u0645\u0627\u062a"
ITEM = SimpleNamespace(category="vocabulary")
DIFF = SimpleNamespace(category="differences")


def parsed(items, story="", rules=()):
    return SimpleNamespace(items=list(items), story_text=story, rules=list(rules))


def test_a_complete_answer_passes():
    assert extractor.structure_problem(COURSE, parsed([ITEM], "a story", ["r"]), ANNOUNCED) == ""


def test_only_a_differences_item_is_an_incomplete_answer_for_a_lesson_that_announces_everything():
    problem = extractor.structure_problem(COURSE, parsed([DIFF]), ANNOUNCED)
    assert "vocabulary" in problem and "story" in problem and "rules" in problem


def test_a_section_the_transcript_never_announces_is_not_demanded():
    assert extractor.structure_problem(COURSE, parsed([ITEM]), "just some words, no announcements") == ""


def test_a_course_without_announced_sections_is_never_checked():
    course = SimpleNamespace(announced_sections=())
    assert extractor.structure_problem(course, parsed([]), ANNOUNCED) == ""


def test_evict_forgets_the_stored_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "CACHE_DIR", tmp_path)
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "1")
    config = SimpleNamespace(system_instruction="s", response_schema=None, temperature=0.2, thinking_config=None)
    path = gateway._cache_file("contents", config)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"text": "x"}', encoding="utf-8")
    gateway.evict("contents", config)
    assert not path.exists()
    gateway.evict("contents", config)  # already gone: no error

