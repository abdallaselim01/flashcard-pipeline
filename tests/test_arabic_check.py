"""The Arabic check: a model names corrections, the code carries out only the narrow, allowed shape of edit."""
import inspect
import re
from types import SimpleNamespace

import pytest

from flashcards import arabic_check as ac
from flashcards import pipeline
from flashcards.extractor import ComparePart, ExtractionOutcome, RuleItem, VocabItem

BAD, GOOD = "\u0628\u0631\u0642\u064a\u0629", "\u0628\u0631\u0642\u0628\u0629"          # a misheard word and the one he said
PAST, PRESENT = "\u0647\u0645\u0633\u062a", "\u064a\u0647\u0645\u0633"                   # past tense and present of one verb


def fix(card, wrong, right, kind="misheard"):
    return ac.Fix(card=card, kind=kind, wrong=wrong, right=right, why="why")


def word(term="boots", meaning=f"\u062d\u0630\u0627\u0621 {BAD}", note=""):
    return VocabItem(term=term, meaning=meaning, notes=note, category="vocabulary")


def test_a_misheard_word_is_replaced_in_the_meaning_and_the_note():
    w = word(note=f"\u0643\u0644\u0645\u0629 {BAD} \u0647\u0646\u0627")
    rec = ac.apply_fixes({"c1": w}, [fix("c1", BAD, GOOD)])
    assert rec[0]["applied"] and GOOD in w.meaning and GOOD in w.notes and BAD not in w.meaning + w.notes


def test_a_comparison_keeps_its_body_and_its_parts_in_step_and_a_rule_gets_every_occurrence():
    d = VocabItem(term="a vs. b", meaning="", category="differences", body=f"{BAD} \u0648 {BAD}",
                  compare=[ComparePart(term="a", definition=f"x {BAD}"), ComparePart(term="b", definition="y")])
    r = RuleItem(parent_rule="R", sub_topic="S", explanation=f"{BAD} and {BAD}")
    rec = ac.apply_fixes({"c1": d, "r1": r}, [fix("c1", BAD, GOOD), fix("r1", BAD, GOOD)])
    assert all(x["applied"] for x in rec)
    assert BAD not in d.body + d.compare[0].definition + r.explanation and d.body.count(GOOD) == 2 and r.explanation.count(GOOD) == 2


def test_a_base_form_changes_the_meaning_of_a_word_card_only():
    w = word("whisper", PAST, note=PAST)
    rec = ac.apply_fixes({"c1": w}, [fix("c1", PAST, PRESENT, "base_form")])
    assert rec[0]["applied"] and w.meaning == PRESENT and w.notes == PAST            # the note is not touched
    d = VocabItem(term="a vs. b", meaning="", category="differences", body=PAST)
    r = RuleItem(parent_rule="R", sub_topic="S", explanation=PAST)
    rec = ac.apply_fixes({"c1": d, "r1": r}, [fix("c1", PAST, PRESENT, "base_form"), fix("r1", PAST, PRESENT, "base_form")])
    assert [x["applied"] for x in rec] == [False, False] and d.body == PAST and r.explanation == PAST


@pytest.mark.parametrize("fx, why", [
    (fix("zz", BAD, GOOD), "no such card"),
    (fix("c1", BAD, GOOD, "style"), "unknown kind"),
    (fix("c1", BAD, BAD), "empty or unchanged"),
    (fix("c1", BAD, ""), "empty or unchanged"),
    (fix("c1", "boots", "shoes"), "English text is never edited"),
    (fix("c1", BAD, f"{GOOD} {GOOD}"), "word-for-word"),
    (fix("c1", " ".join([BAD] * 4), " ".join([GOOD] * 4)), "word-for-word"),                    # four words is too many
    (fix("c1", BAD[1:], GOOD[1:]), "not in the card"),                                  # a part of a longer word is not the word
])
def test_a_correction_outside_the_allowed_shape_changes_nothing(fx, why):
    w = word()
    before = (w.meaning, w.notes)
    rec = ac.apply_fixes({"c1": w}, [fx])
    assert not rec[0]["applied"] and why in rec[0]["refused"] and (w.meaning, w.notes) == before


def test_the_model_sees_the_whole_transcript_and_every_card_with_an_id_and_the_fixes_are_carried_out(monkeypatch):
    seen, saved = {}, []
    outcome = ExtractionOutcome(items=[word()], model_used="m",
                                rules=[RuleItem(parent_rule="R", sub_topic="S", explanation=f"{BAD}")])

    def fake_call(client, models, system, schema, text, log, label):
        seen.update(system=system, text=text, label=label, schema=schema)
        return "m", ac.Review(fixes=[fix("c1", BAD, GOOD), fix("r1", BAD, GOOD), fix("r9", BAD, GOOD)])

    monkeypatch.setattr(ac, "_call", fake_call)
    monkeypatch.setattr(ac, "make_client", lambda: None)
    monkeypatch.setattr(ac, "_get_models", lambda course: ["m"])
    monkeypatch.setattr(ac, "audit", SimpleNamespace(save=lambda n, o: saved.append(n), event=lambda *a, **k: None))
    lines = []
    rec = ac.check_arabic(SimpleNamespace(), outcome, "line one\n\nline two", lines.append)
    assert seen["label"] == "arabic_check" and seen["system"] is ac.SYSTEM and seen["schema"] is ac.Review
    assert "TRANSCRIPT:\nline one\nline two" in seen["text"] and '"id": "c1"' in seen["text"] and '"id": "r1"' in seen["text"]
    assert [r["applied"] for r in rec] == [True, True, False] and GOOD in outcome.items[0].meaning and GOOD in outcome.rules[0].explanation
    assert saved == ["arabic_check_applied"]
    assert any("2 correction(s) applied, 1 refused" in l for l in lines) and any("refused a correction" in l for l in lines)


def test_it_is_fail_closed_when_no_model_answers(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("QUOTA_EXHAUSTED")
    monkeypatch.setattr(ac, "_call", boom)
    monkeypatch.setattr(ac, "make_client", lambda: None)
    monkeypatch.setattr(ac, "_get_models", lambda course: ["m"])
    with pytest.raises(RuntimeError, match="QUOTA_EXHAUSTED"):
        ac.check_arabic(SimpleNamespace(), ExtractionOutcome(items=[word()], model_used="m"), "t", lambda *_: None)


def test_the_prompt_has_no_arabic_and_the_pipeline_runs_the_check_in_the_sectioned_path_only():
    assert not re.search("[\u0600-\u06FF]", ac.SYSTEM)
    src = inspect.getsource(pipeline._extract_and_push)
    sectioned = src[src.index('getattr(course, "sectioned", False)'):src.index("else:", src.index('getattr(course, "sectioned", False)'))]
    assert "check_arabic(" in sectioned and sectioned.index("complete_outcome(") < sectioned.index("check_arabic(")
    assert 'stage_done("arabic_check")' in sectioned and "stage_done(_st)" not in src
    tail = src[src.index("Meaning status after selection") - 600:src.index("Meaning status after selection")]
    assert 'if not getattr(course, "sectioned", False)' in tail and 'rlog.stage_done("verify_items")' in tail
