"""tagsync.py: lesson / cycle tags follow the archive's current numbering, not the numbering a card was made under."""
import re
from unittest.mock import patch

from flashcards import anki, archive, tagsync
from flashcards.courses import get_course

from _fake_review_anki import lessons, section

COURSE = get_course("example_course")
N = archive.CYCLE_SIZE
VOCAB = f"{COURSE.deck_name}::Vocabulary"


class _Anki:
    """The few AnkiConnect actions tagsync uses, over notes that each know their deck."""

    def __init__(self, notes):
        self.notes = {n["noteId"]: {"fields": {"Back": {"value": ""}}, **n} for n in notes}

    def invoke(self, action, **p):
        if action == "findNotes":
            include = re.match(r'"deck:([^"]+)"', p["query"]).group(1)
            exclude = re.search(r' -"deck:([^"]+)"', p["query"])
            return [i for i, n in self.notes.items()
                    if (n["deck"] == include or n["deck"].startswith(include + "::")) and not (exclude and n["deck"] == exclude.group(1))]
        if action == "notesInfo":
            return [self.notes[i] for i in p["notes"]]
        tags = p["tags"].split()
        for i in p["notes"]:
            cur = self.notes[i]["tags"]
            self.notes[i]["tags"] = cur + [t for t in tags if t not in cur] if action == "addTags" else [t for t in cur if t not in tags]
        return None


def _sync(fake, ordered):
    with patch.object(archive, "ordered_lessons", return_value=lessons(ordered)), patch.object(tagsync, "_invoke", fake.invoke):
        return tagsync.sync_lesson_tags(COURSE, log=lambda *_: None)


def test_a_card_is_retagged_when_its_lesson_moves_to_another_number_and_cycle():
    ordered = [f"v{i:02d}" for i in range(1, N + 2)]             # the card's lesson is now number N+1: first of cycle 2
    vid = ordered[-1]
    fake = _Anki([{"noteId": 1, "deck": VOCAB, "tags": [f"vid_{vid}", "lesson_01", "cycle_01", "vocabulary"]}])
    assert _sync(fake, ordered) == 1
    assert sorted(fake.notes[1]["tags"]) == sorted([f"vid_{vid}", f"lesson_{N + 1:02d}", "cycle_02", "vocabulary"])


def test_a_rule_card_follows_its_sections_not_the_tags_it_has():
    back = anki._render_rule_sections([section("Rule one"), section("Rule two")], ["vA", "vC"])
    fake = _Anki([{"noteId": 2, "deck": f"{COURSE.deck_name}::Rules", "fields": {"Back": {"value": back}},
                   "tags": ["rule", "vid_vB", "lesson_02", "cycle_01"]}])
    assert _sync(fake, ["vA", "vB", "vC"]) == 1
    assert sorted(fake.notes[2]["tags"]) == sorted(["rule", "vid_vA", "vid_vC", "lesson_01", "lesson_03", "cycle_01"])


def test_a_card_naming_no_lesson_is_left_alone_and_a_second_pass_changes_nothing():
    fake = _Anki([{"noteId": 3, "deck": VOCAB, "tags": ["lesson_09", "cycle_04"]},
                  {"noteId": 4, "deck": VOCAB, "tags": ["vid_vA"]}])
    assert _sync(fake, ["vA"]) == 1                                # only the card that names a lesson
    assert fake.notes[3]["tags"] == ["lesson_09", "cycle_04"]
    assert sorted(fake.notes[4]["tags"]) == ["cycle_01", "lesson_01", "vid_vA"]
    assert _sync(fake, ["vA"]) == 0


def test_a_failure_is_logged_and_never_raised():
    def down(*a, **k):
        raise RuntimeError("AnkiConnect down")
    messages = []
    with patch.object(archive, "ordered_lessons", return_value=lessons(["vA"])), patch.object(tagsync, "_invoke", down):
        assert tagsync.sync_lesson_tags(COURSE, log=messages.append) == 0
    assert messages and "Could not refresh" in messages[0]