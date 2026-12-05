"""A known word that a later lesson teaches again: the lesson's note is added to the existing card when it adds something."""
import inspect
import re
from types import SimpleNamespace

import pytest

from flashcards import anki, pipeline
from flashcards import note_merge as nm
from flashcards.extractor import VocabItem

ARABIC_NOTE = "\u0627\u0644\u0640 prefix \u0647\u0646\u0627 dis"
OLD_NOTE = "\u0645\u0644\u0627\u062d\u0638\u0629 \u0642\u062f\u064a\u0645\u0629"
VID = "NEWVID"


def item(term="discount", notes=ARABIC_NOTE, category="vocabulary"):
    return VocabItem(term=term, meaning="\u062e\u0635\u0645", notes=notes, category=category)


def note(nid, term="discount", notes="", tags=("example_course", "vocabulary", "vid_OLDVID"), back=None):
    return {"noteId": nid, "tags": list(tags),
            "fields": {"Front": {"value": f"{term} [sound:{term}.mp3]"},
                       "Back": {"value": back if back is not None else anki._format_back(item(term, notes))}}}


class FakeAnki:
    def __init__(self, notes):
        self.notes, self.calls = notes, []

    def __call__(self, action, **p):
        self.calls.append((action, p))
        if action == "findNotes":
            return [n["noteId"] for n in self.notes]
        if action == "notesInfo":
            return [n for n in self.notes if n["noteId"] in p["notes"]]
        if action == "updateNoteFields":
            return None
        raise AssertionError(action)


@pytest.fixture
def env(monkeypatch):
    state = SimpleNamespace(asked=[], saved=[], verdicts=lambda ids: {i: True for i in ids})

    def fake_call(client, models, system, schema, text, log, label):
        import json
        asked = json.loads(text)
        state.asked.append((label, system, asked))
        return "m", nm.Verdicts(verdicts=[nm.Verdict(id=i, adds=a) for i, a in state.verdicts([x["id"] for x in asked]).items()])

    monkeypatch.setattr(nm, "_call", fake_call)
    monkeypatch.setattr(nm, "make_client", lambda: None)
    monkeypatch.setattr(nm, "_get_models", lambda course: ["m"])
    monkeypatch.setattr(nm, "audit", SimpleNamespace(save=lambda n, o: state.saved.append(n), event=lambda *a, **k: None))

    def use(notes):
        fake = FakeAnki(notes)
        monkeypatch.setattr(nm, "_invoke", fake)
        return fake

    state.use = use
    return state


def plan(items, tags=(f"vid_{VID}", "lesson_04")):
    return nm.plan_note_additions(SimpleNamespace(), "deck::Vocabulary", items, list(tags), lambda *_: None)


def test_a_note_that_adds_something_goes_to_the_old_card_word_for_word_with_the_lesson_stamp(env):
    env.use([note(7)])
    ops = plan([item()])
    assert [o["note_id"] for o in ops] == [7] and ops[0]["vid"] == VID
    back = ops[0]["back_html"]
    old = note(7)["fields"]["Back"]["value"]
    assert back.startswith(old[:-len(nm._TAIL)]) and back.endswith(nm._TAIL)
    assert f'<div class="vocab-note" data-vid="{VID}">' in back and nm._LABEL in back          # a card without a note gets the label too
    assert env.asked[0][0] == "note_merge" and env.asked[0][2][0]["new_note"] == ARABIC_NOTE and env.asked[0][2][0]["id"] == "n1"
    assert not re.search("[\u0600-\u06FF]", nm.SYSTEM) and env.saved == ["note_merge_plan"]


def test_a_card_that_already_has_a_note_gets_another_note_without_a_second_label(env):
    env.use([note(7, notes=OLD_NOTE)])
    back = plan([item()])[0]["back_html"]
    assert back.count(nm._LABEL) == 1 and back.count('class="vocab-note"') == 2 and OLD_NOTE in back


def test_a_note_the_model_says_adds_nothing_is_not_added(env):
    env.use([note(7)])
    env.verdicts = lambda ids: {i: False for i in ids}
    assert plan([item()]) == []


def test_a_verdict_the_model_did_not_give_counts_as_nothing_to_add(env):
    env.use([note(7)])
    env.verdicts = lambda ids: {}
    assert plan([item()]) == []


@pytest.mark.parametrize("notes, items, tags", [
    ([note(7, tags=("vocabulary", f"vid_{VID}"))], [item()], (f"vid_{VID}",)),                     # the card was made from this lesson
    ([note(7, back=note(7)["fields"]["Back"]["value"][:-12] + f'<div class="vocab-note" data-vid="{VID}">x</div></div></div>')],
     [item()], (f"vid_{VID}",)),                                                                    # this lesson already added its note
    ([note(7)], [item()], ("lesson_04",)),                                                         # no lesson id to stamp it with
    ([note(7)], [item(notes="  ")], (f"vid_{VID}",)),                                              # no note to add
    ([note(7)], [item(category="differences")], (f"vid_{VID}",)),                                  # only word cards
    ([note(7, term="deal")], [item()], (f"vid_{VID}",)),                                           # no card for this word
])
def test_nothing_is_asked_or_changed_when_there_is_nothing_to_add(env, notes, items, tags):
    env.use(notes)
    assert plan(items, tags) == [] and env.asked == []


def test_the_same_word_twice_in_a_lesson_is_asked_once_and_an_unknown_layout_is_left_alone(env):
    env.use([note(7), note(8, term="bargain", back="<div>something else</div>")])
    ops = plan([item(), item(), item("bargain", "x")])
    assert [o["term"] for o in ops] == ["discount"] and [a["word"] for a in env.asked[0][2]] == ["discount", "bargain"]


def test_it_is_fail_closed_when_the_model_cannot_answer(env, monkeypatch):
    env.use([note(7)])
    monkeypatch.setattr(nm, "_call", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("QUOTA_EXHAUSTED")))
    with pytest.raises(RuntimeError, match="QUOTA_EXHAUSTED"):
        plan([item()])


def test_commit_writes_each_planned_back_and_nothing_else(env):
    fake = env.use([note(7)])
    ops = plan([item()])
    fake.calls.clear()
    assert nm.commit_note_additions(ops, lambda *_: None) == 1
    assert fake.calls == [("updateNoteFields", {"note": {"id": 7, "fields": {"Back": ops[0]["back_html"]}}})]
    fake.calls.clear()
    assert nm.commit_note_additions([], lambda *_: None) == 0 and fake.calls == []


def test_the_pipeline_plans_before_anything_is_written_and_commits_after_the_new_cards():
    src = inspect.getsource(pipeline._extract_and_push)
    assert src.index("plan_note_additions(") < src.index('audit.save("pre_push_state"') < src.index("push_new_items(")
    assert src.index("push_new_items(") < src.index("commit_note_additions(") < src.index("sync_lesson_tags(")
    assert src.count("vocab_deck = ") == 1
