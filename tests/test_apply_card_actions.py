"""scripts/apply_card_actions.py: a card is retagged or removed only when the teacher's words agree."""
import importlib.util
from pathlib import Path

import pytest

TRANSCRIPTS = {
    "L3": "whisper | يهمس أو يتكلم بصوت واطي.",
    "L5": "stylish | يعني شخص شيك.\nelegant | راقي أو أنيق.",
    "L9": "He bought a chicken | اشترى دجاجة.",
}


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "apply_card_actions.py"
    spec = importlib.util.spec_from_file_location("apply_card_actions_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _note(tags=("vocabulary",)):
    return {"noteId": 1, "tags": list(tags)}


def test_a_card_without_lesson_tags_goes_to_the_lesson_that_says_its_term(script):
    d = {"action": "retag", "card": "whisper", "vid": "L3"}
    assert script.judge_action(d, _note(), "يهمس", TRANSCRIPTS)[0] == "apply"


def test_a_retag_is_refused_when_the_lesson_never_says_the_term_or_the_card_is_tagged(script):
    assert script.judge_action({"action": "retag", "card": "whisper", "vid": "L5"}, _note(), "يهمس", TRANSCRIPTS)[0] == "skip"
    already = _note(("vocabulary", "vid_L9", "lesson_09"))
    assert script.judge_action({"action": "retag", "card": "whisper", "vid": "L3"}, already, "يهمس", TRANSCRIPTS)[0] == "skip"


def test_a_card_for_something_never_taught_is_removed(script):
    d = {"action": "remove", "card": "chic"}                      # "chicken" must not count as "chic"
    assert script.judge_action(d, _note(), "راقٍ أو أنيق", TRANSCRIPTS)[0] == "apply"


def test_a_card_whose_meaning_a_lesson_supports_is_never_removed(script):
    d = {"action": "remove", "card": "elegant"}
    verdict, reason = script.judge_action(d, _note(), "راقي أو أنيق", TRANSCRIPTS)
    assert verdict == "skip" and "L5" in reason


def test_an_already_suspended_card_and_a_missing_card_are_skipped(script):
    d = {"action": "remove", "card": "chic"}
    assert script.judge_action(d, _note(("vocabulary", "not-in-lesson")), "x", TRANSCRIPTS)[0] == "skip"
    assert script.judge_action(d, None, "", TRANSCRIPTS) == ("skip", "the card no longer exists")


def test_a_wrongly_suspended_card_is_restored_when_the_pipeline_extracts_it_from_the_named_lesson(script):
    d = {"action": "restore", "card": "urge", "vid": "L5"}
    suspended = _note(("vocabulary", "not-in-lesson", "vid_L6", "lesson_06"))
    verdict, reason = script.judge_action(d, suspended, "يلح", TRANSCRIPTS, extracted={"L5": ["urge", "trapped"]})
    assert verdict == "apply" and "extracts it" in reason


def test_a_restore_also_passes_on_his_words_when_there_is_no_snapshot_yet(script):
    transcripts = {"L9": "mince أو minced meat | لحم مفروم، الاتنين صح."}
    d = {"action": "restore", "card": "minced meat", "vid": "L9"}
    suspended = _note(("vocabulary", "not-in-lesson"))
    assert script.judge_action(d, suspended, "لحم مفروم", transcripts)[0] == "apply"


def test_a_restore_is_refused_when_the_lesson_does_not_support_the_card_or_it_is_not_suspended(script):
    d = {"action": "restore", "card": "chic", "vid": "L5"}
    suspended = _note(("vocabulary", "not-in-lesson"))
    assert script.judge_action(d, suspended, "راقٍ أو أنيق", TRANSCRIPTS)[0] == "skip"
    live = _note(("vocabulary",))
    assert script.judge_action({"action": "restore", "card": "elegant", "vid": "L5"}, live, "راقي أو أنيق", TRANSCRIPTS)[0] == "skip"
