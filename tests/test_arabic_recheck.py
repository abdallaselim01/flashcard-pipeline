"""The Arabic recheck: the Arabic check run by hand on the cards of one earlier lesson, straight from Anki."""
import json
from types import SimpleNamespace

import pytest

from flashcards import anki
from flashcards import arabic_check as ac
from flashcards import arabic_recheck as rc
from flashcards.extractor import VocabItem

BAD, GOOD = "\u0628\u0631\u0642\u064a\u0629", "\u0628\u0631\u0642\u0628\u0629"
PAST, PRESENT = "\u0647\u0645\u0633\u062a", "\u064a\u0647\u0645\u0633"
VID, OTHER = "LESSON1", "LESSON2"


def word(term, meaning, notes=""):
    return anki._format_back(VocabItem(term=term, meaning=meaning, notes=notes, category="vocabulary"))


def note(nid, front, back, tags=(f"vid_{VID}", "vocabulary")):
    return {"noteId": nid, "tags": list(tags), "fields": {"Front": {"value": front}, "Back": {"value": back}}}


RULE = (f'<div class="rule-section" data-vid="{VID}"><div class="rule-section-title">T</div><p>{BAD} one</p></div>'
        f'<div class="rule-section" data-vid="{OTHER}"><p>{BAD} two</p></div>')
STORE = [
    note(1, "boots [sound:b.mp3]", word("boots", f"\u062d\u0630\u0627\u0621 {BAD}", f"\u0643\u0644\u0645\u0629 {BAD}")),
    note(2, "whisper [sound:w.mp3]", word("whisper", PAST, PAST)),
    note(3, "a vs. b", f'<div dir="rtl"><span title="{BAD}">{BAD}</span> text</div>', tags=(f"vid_{VID}", "comparison")),
    note(4, "Rule", RULE, tags=(f"vid_{VID}", f"vid_{OTHER}", "rule")),
    note(5, "story", f"<p>English only {BAD}</p>", tags=(f"vid_{VID}", "story")),
]


class Env:
    def __init__(self, monkeypatch, fixes):
        self.calls, self.shown, self.backups = [], [], []
        self.store = {n["noteId"]: json.loads(json.dumps(n)) for n in STORE}

        def invoke(action, **p):
            self.calls.append((action, p))
            if action == "findNotes":
                return list(self.store)
            if action == "notesInfo":
                return [self.store[i] for i in p["notes"]]
            if action == "updateNoteFields":
                self.store[p["note"]["id"]]["fields"].update({k: {"value": v} for k, v in p["note"]["fields"].items()})
                return None
            raise AssertionError(action)

        def call(client, models, system, schema, text, log, label):
            self.shown = json.loads(text.split("CARDS:\n", 1)[1])
            self.label, self.system, self.text = label, system, text
            return "m", ac.Review(fixes=fixes)

        monkeypatch.setattr(rc, "_invoke", invoke)
        monkeypatch.setattr(rc, "_call", call)
        monkeypatch.setattr(rc, "make_client", lambda: None)
        monkeypatch.setattr(rc, "_get_models", lambda course: ["m"])
        monkeypatch.setattr(rc, "backup_collection", lambda reason, log=print: self.backups.append(reason) or "path")
        monkeypatch.setattr(rc.archive, "ordered_lessons", lambda cid: [SimpleNamespace(video_id=VID, transcript_text="line a\n\nline b")])

    def back(self, nid):
        return self.store[nid]["fields"]["Back"]["value"]

    def run(self, apply):
        return rc.recheck_lesson(SimpleNamespace(id="c", deck_name="d"), 1, apply=apply, log=lambda *_: None)


def fx(card, wrong, right, kind="misheard"):
    return ac.Fix(card=card, kind=kind, wrong=wrong, right=right, why="why")


def test_the_model_sees_the_transcript_and_the_cards_of_that_lesson_only_in_the_check_shape(monkeypatch):
    env = Env(monkeypatch, [])
    env.run(False)
    assert env.label == "arabic_recheck_1" and env.system is ac.SYSTEM and "TRANSCRIPT:\nline a\nline b" in env.text
    kinds = {c["id"]: c["kind"] for c in env.shown}
    assert kinds == {"n1": "word", "n2": "word", "n3": "comparison", "n4": "rule"}                  # the story is not shown
    assert env.shown[0]["meaning"] == f"\u062d\u0630\u0627\u0621 {BAD}" and env.shown[3]["text"].count(BAD) == 1   # this lesson's section only


def test_a_dry_run_writes_nothing_and_an_apply_backs_up_first_and_writes_only_text(monkeypatch):
    env = Env(monkeypatch, [fx("n1", BAD, GOOD), fx("n3", BAD, GOOD)])
    before = {i: env.back(i) for i in env.store}
    recs = env.run(False)
    assert [r["applied"] for r in recs] == [True, True] and {i: env.back(i) for i in env.store} == before
    assert env.backups == [] and not [c for c in env.calls if c[0] == "updateNoteFields"]
    env.run(True)
    assert env.backups == ["arabic_recheck"] and BAD not in env.back(1) and GOOD in env.back(1) and env.back(1).count(GOOD) == 2
    assert f'title="{BAD}"' in env.back(3) and f">{GOOD}</span>" in env.back(3)                      # the attribute is not text
    assert env.back(2) == before[2] and env.back(5) == before[5]


def test_a_base_form_changes_the_meaning_only_and_a_rule_card_changes_only_this_lessons_sections(monkeypatch):
    env = Env(monkeypatch, [fx("n2", PAST, PRESENT, "base_form"), fx("n4", BAD, GOOD), fx("n3", PAST, PRESENT, "base_form")])
    recs = env.run(True)
    assert [r["applied"] for r in recs] == [True, True, False]
    meaning = anki._format_back(VocabItem(term="whisper", meaning=PRESENT, notes=PAST, category="vocabulary"))
    assert env.back(2) == meaning                                                                    # the note keeps its own word
    assert f"{GOOD} one" in env.back(4) and f"{BAD} two" in env.back(4)
    assert "meaning" in recs[2]["refused"] or "where" in recs[2]["refused"]


def test_corrections_outside_the_allowed_shape_are_refused_and_nothing_is_written(monkeypatch):
    env = Env(monkeypatch, [fx("n9", BAD, GOOD), fx("n1", "boots", "shoes"), fx("n1", BAD, f"{GOOD} {GOOD}"), fx("n1", PAST, PRESENT)])
    before = {i: env.back(i) for i in env.store}
    recs = env.run(True)
    assert [r["applied"] for r in recs] == [False] * 4 and {i: env.back(i) for i in env.store} == before
    assert env.backups == [] and not [c for c in env.calls if c[0] == "updateNoteFields"]


def test_it_stops_when_the_backup_fails_and_when_there_is_no_transcript(monkeypatch):
    env = Env(monkeypatch, [fx("n1", BAD, GOOD)])
    monkeypatch.setattr(rc, "backup_collection", lambda reason, log=print: None)
    with pytest.raises(RuntimeError, match="backup failed"):
        env.run(True)
    assert BAD in env.back(1)
    monkeypatch.setattr(rc.archive, "ordered_lessons", lambda cid: [SimpleNamespace(video_id=VID, transcript_text=None)])
    with pytest.raises(ValueError, match="no saved transcript"):
        env.run(False)
    with pytest.raises(ValueError, match="holds 1 lesson"):
        rc.recheck_lesson(SimpleNamespace(id="c", deck_name="d"), 3, log=lambda *_: None)
