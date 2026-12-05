"""The rule cards in two phases: plan_rule_updates decides (reads Anki, calls the model, writes NOTHING);
commit_rule_updates writes what was decided (no model, no decision)."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from flashcards import anki
from flashcards.rule_merge import RuleMergeDecision

from test_rule_section_lessons import _FakeAnki, _sec

WRITES = ("updateNoteFields", "addTags", "addNotes")


class _Recording(_FakeAnki):
    def __init__(self, notes):
        super().__init__(notes)
        self.written = []

    def invoke(self, action, **p):
        if action in WRITES:
            self.written.append(action)
        return super().invoke(action, **p)


def _rule(name="Reported Speech"):
    return SimpleNamespace(parent_rule=name)


def _plan(fake, rules, decisions):
    with patch.object(anki, "_invoke", fake.invoke), patch("flashcards.rule_merge.merge_rule_update", side_effect=decisions):
        return anki.plan_rule_updates("D::Rules", rules, extra_tags=["vid_LESSON4AAAA"], log=lambda *_: None)


def _commit(fake, ops):
    with patch.object(anki, "_invoke", fake.invoke), patch.object(anki, "ensure_deck"), patch.object(anki, "ensure_note_type"):
        return anki.commit_rule_updates("D::Rules", "Basic", ops, extra_tags=["vid_LESSON4AAAA"], log=lambda *_: None)


NEW = RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="Reported Speech")


def test_planning_writes_nothing_and_committing_writes_what_was_planned():
    fake = _Recording([])
    ops = _plan(fake, [_rule()], [NEW])
    assert [o["kind"] for o in ops] == ["create"] and fake.written == [] and fake.notes == {}
    assert _commit(fake, ops) == (1, 0)
    (note,) = fake.notes.values()
    assert anki._parse_section_vids(note["fields"]["Back"]["value"]) == ["LESSON4AAAA"]


def test_a_second_rule_of_the_same_lesson_merges_into_the_card_the_first_one_will_create():
    fake = _Recording([])
    second = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Reported Speech")
    ops = _plan(fake, [_rule(), _rule()], [NEW, second])
    assert [o["kind"] for o in ops] == ["create"]                         # one card, not two and not create+update
    assert _commit(fake, ops) == (1, 0)
    (note,) = fake.notes.values()
    assert anki._parse_section_vids(note["fields"]["Back"]["value"]) == ["LESSON4AAAA", "LESSON4AAAA"]


def test_an_update_of_an_existing_card_is_planned_then_written():
    back = anki._rtl_wrap(anki._render_rule_sections([_sec("Intro")], ["OLDLESSON1A"]))
    fake = _Recording([{"noteId": 1, "tags": ["rule"], "fields": {"Front": {"value": "Reported Speech"}, "Back": {"value": back}}}])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Reported Speech")
    ops = _plan(fake, [_rule()], [decision])
    assert [(o["kind"], o["note_id"]) for o in ops] == [("update", 1)] and fake.written == []
    assert _commit(fake, ops) == (0, 1)
    assert anki._parse_section_vids(fake.notes[1]["fields"]["Back"]["value"]) == ["OLDLESSON1A", "LESSON4AAAA"]


def test_a_failed_merge_stops_the_plan_instead_of_being_swallowed():
    fake = _Recording([])
    with pytest.raises(RuntimeError, match="down"):
        _plan(fake, [_rule()], RuntimeError("down"))
    assert fake.written == []


def test_nothing_planned_commits_nothing():
    assert _commit(_Recording([]), []) == (0, 0)
