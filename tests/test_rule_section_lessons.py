"""Per-section lesson attribution on cumulative rule cards.

A rule card accumulates one section per lesson that taught another part of the rule.
Each section is stamped with the video id of the lesson that contributed it
(data-vid), so the cycle-review page can show only the sections taught in a given
cycle. These tests pin down: the stamp round-trips, an update keeps every existing
section's attribution and stamps only what the current lesson appended, and the
review page splits/filters sections by the lesson they came from.
"""
from types import SimpleNamespace
from unittest.mock import patch

from flashcards import anki, review
from flashcards.rule_merge import RuleMergeDecision, RuleSection


def _sec(title):
    return RuleSection(title=title, explanation=f"{title} explanation", examples=[f"{title} example"])


# ---------------------------------------------------------------- render / parse

def test_sections_are_stamped_with_their_video_id_and_parse_back_in_order():
    html = anki._render_rule_sections([_sec("A"), _sec("B")], ["vidAAAAAAAA", "vid-BBBBBBB"])
    assert 'data-vid="vidAAAAAAAA"' in html
    assert anki._parse_section_vids(html) == ["vidAAAAAAAA", "vid-BBBBBBB"]


def test_sections_without_a_vid_get_no_attribute_and_parse_as_None():
    html = anki._render_rule_sections([_sec("A"), _sec("B")])
    assert "data-vid" not in html
    assert anki._parse_section_vids(html) == [None, None]


def test_a_mixed_card_reports_which_sections_are_unattributed():
    html = anki._render_rule_sections([_sec("old"), _sec("new")], [None, "vidNEWNEWNE"])
    assert anki._parse_section_vids(html) == [None, "vidNEWNEWNE"]


def test_vid_is_read_from_the_lesson_tags():
    assert anki._vid_from_tags(["vid_abc-123_X", "lesson_05", "cycle_01"]) == "abc-123_X"
    assert anki._vid_from_tags(["lesson_05"]) is None
    assert anki._vid_from_tags(None) is None


# ---------------------------------------------------------------- plan_rule_updates / commit_rule_updates

class _FakeAnki:
    """Just enough of AnkiConnect for plan/commit_rule_updates: one Rules deck of notes."""

    def __init__(self, notes):
        self.notes = {n["noteId"]: n for n in notes}
        self.next_id = 9000

    def invoke(self, action, **p):
        if action == "findNotes":
            return list(self.notes)
        if action == "notesInfo":
            return [self.notes[i] for i in p["notes"]]
        if action == "updateNoteFields":
            note = p["note"]
            self.notes[note["id"]]["fields"]["Back"]["value"] = note["fields"]["Back"]
            return None
        if action == "addTags":
            for nid in p["notes"]:
                self.notes[nid]["tags"] += p["tags"].split()
            return None
        if action == "addNotes":
            spec = p["notes"][0]
            self.next_id += 1
            self.notes[self.next_id] = {
                "noteId": self.next_id,
                "tags": list(spec["tags"]),
                "fields": {"Front": {"value": spec["fields"]["Front"]}, "Back": {"value": spec["fields"]["Back"]}},
            }
            return [self.next_id]
        raise AssertionError(f"unexpected AnkiConnect action: {action}")


def _run_push(fake, decision, extra_tags):
    rule = SimpleNamespace(parent_rule="Reported Speech")
    with patch.object(anki, "_invoke", fake.invoke), \
         patch.object(anki, "ensure_deck"), patch.object(anki, "ensure_note_type"), \
         patch("flashcards.rule_merge.merge_rule_update", return_value=decision):
        ops = anki.plan_rule_updates("D::Rules", [rule], extra_tags=extra_tags, log=lambda *_: None)
        return anki.commit_rule_updates("D::Rules", "Basic", ops, extra_tags=extra_tags, log=lambda *_: None)


def test_a_new_rule_card_is_stamped_with_the_current_lesson():
    fake = _FakeAnki([])
    decision = RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="Reported Speech")
    assert _run_push(fake, decision, ["vid_LESSON4AAAA", "lesson_04", "cycle_01"]) == (1, 0)
    (note,) = fake.notes.values()
    assert anki._parse_section_vids(note["fields"]["Back"]["value"]) == ["LESSON4AAAA"]


def test_an_update_keeps_existing_attributions_and_stamps_only_the_appended_section():
    back = anki._rtl_wrap(anki._render_rule_sections([_sec("Intro")], ["LESSON4AAAA"]))
    fake = _FakeAnki([{"noteId": 1, "tags": ["rule"], "fields": {"Front": {"value": "Reported Speech"}, "Back": {"value": back}}}])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Reported Speech")
    assert _run_push(fake, decision, ["vid_LESSON5BBBB", "lesson_05", "cycle_01"]) == (0, 1)
    assert anki._parse_section_vids(fake.notes[1]["fields"]["Back"]["value"]) == ["LESSON4AAAA", "LESSON5BBBB"]
    assert "vid_LESSON5BBBB" in fake.notes[1]["tags"]


def test_updating_a_legacy_unstamped_card_leaves_old_sections_unattributed_not_misattributed():
    back = anki._rtl_wrap(anki._render_rule_sections([_sec("Old1"), _sec("Old2")]))  # pre-stamp card
    fake = _FakeAnki([{"noteId": 1, "tags": ["rule"], "fields": {"Front": {"value": "Reported Speech"}, "Back": {"value": back}}}])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Reported Speech")
    _run_push(fake, decision, ["vid_LESSON9CCCC", "lesson_09", "cycle_02"])
    assert anki._parse_section_vids(fake.notes[1]["fields"]["Back"]["value"]) == [None, None, "LESSON9CCCC"]


def test_a_restating_update_with_no_new_section_adds_no_new_attribution():
    back = anki._rtl_wrap(anki._render_rule_sections([_sec("Intro")], ["LESSON4AAAA"]))
    fake = _FakeAnki([{"noteId": 1, "tags": ["rule"], "fields": {"Front": {"value": "Reported Speech"}, "Back": {"value": back}}}])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Reported Speech", add_section=False)
    _run_push(fake, decision, ["vid_LESSON5BBBB", "lesson_05", "cycle_01"])
    assert anki._parse_section_vids(fake.notes[1]["fields"]["Back"]["value"]) == ["LESSON4AAAA"]


def test_without_lesson_tags_nothing_is_stamped():
    fake = _FakeAnki([])
    decision = RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="X")
    _run_push(fake, decision, None)
    (note,) = fake.notes.values()
    assert anki._parse_section_vids(note["fields"]["Back"]["value"]) == [None]


# ---------------------------------------------------------------- review page

def test_review_splits_nested_sections_and_reads_their_video_ids():
    back = anki._rtl_wrap(anki._render_rule_sections([_sec("A"), _sec("B")], ["vidAAAAAAAA", None]))
    parts = review._split_rule_sections(back)
    assert [vid for vid, _ in parts] == ["vidAAAAAAAA", None]
    assert "A example" in parts[0][1] and "B example" not in parts[0][1]
    assert "B example" in parts[1][1]


def _review_rules(notes, lessons, cycle_no):
    """Run review._rules_section against fake rule notes and a fake lesson archive."""
    fake = SimpleNamespace(
        invoke=lambda action, **p: [n["noteId"] for n in notes] if action == "findNotes" else notes
    )
    course = SimpleNamespace(id="c", deck_name="D")
    archived = [SimpleNamespace(video_id=v) for v in lessons]
    with patch.object(review, "_invoke", fake.invoke), patch.object(review.archive, "ordered_lessons", return_value=archived):
        return review._rules_section(course, cycle_no)


def _note(nid, title, sections, vids, tags=("rule",)):
    back = anki._rtl_wrap(anki._render_rule_sections(sections, vids))
    return {"noteId": nid, "tags": list(tags), "fields": {"Front": {"value": title}, "Back": {"value": back}}}


def test_review_shows_only_the_sections_taught_in_the_cycle_being_reviewed():
    lessons = [f"vid{i:08d}" for i in range(1, 15)]  # 14 lessons span cycles 1-3 (CYCLE_SIZE = 6)
    note = _note(1, "Reported Speech", [_sec("FromL4"), _sec("FromL10")], [lessons[3], lessons[9]])
    c1, c2 = _review_rules([note], lessons, 1), _review_rules([note], lessons, 2)
    assert "FromL4 example" in c1 and "FromL10 example" not in c1
    assert "FromL10 example" in c2 and "FromL4 example" not in c2


def test_review_skips_a_card_with_nothing_in_the_cycle_and_says_so_when_no_rules_at_all():
    lessons = [f"vid{i:08d}" for i in range(1, 15)]
    note = _note(1, "Reported Speech", [_sec("FromL4")], [lessons[3]])
    assert "Reported Speech" not in _review_rules([note], lessons, 2)
    assert "review-empty" in _review_rules([note], lessons, 2)


def test_review_follows_the_video_id_when_lesson_numbers_shift():
    """A lesson archived later with an EARLIER upload date renumbers everything after it;
    attribution by video id must follow the lesson, not its old number."""
    before = [f"vid{i:08d}" for i in range(1, 15)]
    note = _note(1, "Rule", [_sec("Sec")], [before[review.archive.CYCLE_SIZE - 1]])  # the first cycle's last lesson -> cycle 1
    assert "Sec example" in _review_rules([note], before, 1)
    after = before[:3] + ["vidINSERTED01"] + before[3:]              # an older lesson slips in at #4
    assert "Sec example" not in _review_rules([note], after, 1)      # that lesson is one place later now -> cycle 2
    assert "Sec example" in _review_rules([note], after, 2)


def test_review_shows_a_legacy_unstamped_card_whole_but_only_in_the_cycles_it_is_tagged_with():
    lessons = [f"vid{i:08d}" for i in range(1, 15)]
    note = _note(1, "Legacy", [_sec("OldA"), _sec("OldB")], None, tags=("rule", "cycle_02"))
    assert "OldA example" in _review_rules([note], lessons, 2) and "OldB example" in _review_rules([note], lessons, 2)
    assert "Legacy" not in _review_rules([note], lessons, 1)
