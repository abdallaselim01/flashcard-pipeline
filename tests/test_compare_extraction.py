"""scripts/compare_extraction.py: sorting a lesson's Anki cards against what the pipeline extracts."""
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "compare_extraction.py"
    spec = importlib.util.spec_from_file_location("compare_extraction_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _card(nid, term, tags=("vocabulary",), meaning="m"):
    return {"note_id": nid, "term": term, "meaning": meaning, "tags": list(tags)}


def test_cards_the_pipeline_still_extracts_are_both_and_the_rest_are_only_in_anki(script):
    lesson = [_card(1, "tea"), _card(2, "coffee"), _card(3, "chic")]
    r = script.compare(lesson, lesson, [{"term": "tea"}, {"term": "coffee"}])
    assert [c["term"] for c in r["both"]] == ["tea", "coffee"]
    assert [c["term"] for c in r["only_anki"]] == ["chic"]


def test_a_card_already_suspended_as_not_in_lesson_is_listed_apart(script):
    lesson = [_card(1, "tea"), _card(2, "rug", tags=("vocabulary", "not-in-lesson"))]
    r = script.compare(lesson, lesson, [{"term": "tea"}])
    assert [c["term"] for c in r["suspended"]] == ["rug"] and r["only_anki"] == []


def test_an_extracted_word_is_elsewhere_when_a_card_exists_under_another_lesson_else_missing(script):
    lesson = [_card(1, "tea")]
    deck = lesson + [_card(9, "whisper", tags=("vocabulary", "vid_other"))]
    r = script.compare(lesson, deck, [{"term": "tea"}, {"term": "whisper", "meaning": "يهمس"}, {"term": "beer", "meaning": "بيرة"}])
    assert [e["term"] for e in r["extracted_elsewhere"]] == ["whisper"] and r["extracted_elsewhere"][0]["cards"] == [9]
    assert [e["term"] for e in r["extracted_missing"]] == ["beer"]


def test_a_term_matches_across_tense_and_number_like_the_pipelines_dedup(script):
    lesson = [_card(1, "flower bed")]
    r = script.compare(lesson, lesson, [{"term": "flower beds"}])
    assert len(r["both"]) == 1 and r["only_anki"] == []
