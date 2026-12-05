"""formatting_check.py: the F1-F6 checks give the right verdict on a good card and on a bad one."""
from unittest.mock import patch

from flashcards import formatting_check

CSS = ".card { background: #1e1e1e; color: #f0f0f0; }"
GOOD = {"noteId": 1, "fields": {"Front": {"value": "stock"},
                                "Back": {"value": '<div dir="rtl">\u0627\u0644\u0645\u062e\u0632\u0648\u0646 <span dir="ltr">stock</span></div>'}}}
BAD = {"noteId": 2, "fields": {"Front": {"value": "grab"},
                               "Back": {"value": "<div>\u064a\u0645\u0633\u0643 grab \\n</div>"}}}


def _statuses(notes):
    def invoke(action, **p):
        if action == "modelStyling":
            return {"css": CSS}
        if action == "findNotes":
            return [n["noteId"] for n in notes]
        if action == "notesInfo":
            return [n for n in notes if n["noteId"] in p["notes"]]
        raise AssertionError(action)
    with patch.object(formatting_check, "_invoke", invoke):
        results, count = formatting_check.check_formatting("Deck", "Model")
    return {i: s for i, s, _ in results}, count


def test_a_good_card_passes_every_scored_check():
    status, count = _statuses([GOOD])
    assert count == 1
    assert [status[k] for k in ("F1", "F2", "F3", "F6")] == ["PASS"] * 4


def test_unmarked_latin_a_missing_rtl_direction_and_escape_residue_are_all_caught():
    status, count = _statuses([GOOD, BAD])
    assert count == 2
    assert [status[k] for k in ("F2", "F3", "F6")] == ["FAIL"] * 3


def test_an_english_rule_section_title_is_not_flagged_but_latin_inside_arabic_text_is():
    """The checker is fed the renderer's own output: a title block the renderer emits on purpose must not read as a leak."""
    from types import SimpleNamespace

    from flashcards import anki
    section = SimpleNamespace(title="Introduction and Converting Simple Statements", explanation="\u0634\u0631\u062d", examples=["An example."])
    card = '<div dir="rtl">' + anki._render_rule_sections([section], ["vidAAAAAAAA"]) + "</div>"
    assert formatting_check.unmarked_latin(card) == []
    assert formatting_check.unmarked_latin('<div dir="rtl">\u0643\u0644\u0645\u0629 word \u0647\u0646\u0627</div>') == ["word"]
