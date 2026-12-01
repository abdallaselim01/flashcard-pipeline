"""Duplicate sections on cumulative rule cards.

One lesson that is processed more than once (a replay, a re-run after a prompt fix) or that
yields overlapping rule items used to append the same content again, so a card showed the
same explanation and the same teacher examples two or three times. These tests pin down the
root-cause fix: a deterministic same-lesson/same-examples check (rule_sections.py) that the
live pipeline applies before AND after the merge model, and that the cleanup script and the
health check reuse -- while sections of DIFFERENT lessons are never merged away.
"""
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from flashcards import anki, rule_sections
from flashcards.rule_merge import RuleMergeDecision, RuleSection

# The real duplicate found on the "Past Perfect Continuous" card (lesson 18): the same teacher
# sentences, worded slightly differently by each run.
PPC_A = ["He was very tired because he had been running.",
         "The street was wet because it had been raining all night.",
         "The children were dirty because they had been playing in the playground."]
PPC_B = ["He was very tired because he had been running and playing football for two hours.",
         "The street was wet because it had been raining all night.",
         "The children were dirty because they had been playing in the playground."]
PPC_C = ["The street was wet because it had been raining all night.",
         "The children were dirty because they had been playing in the playground."]
BY_THE_TIME_A = ["By the time the fridge started talking Spanish, Ali had connected it to the neighbor's Wi-Fi.",
                 "By the time Omar shouted, Sarah had already switched off the air conditioner."]
BY_THE_TIME_B = ["By the time the fridge started speaking Spanish, Ali had already connected it to Wi-Fi.",
                 "By the time Omar shouted, Sarah had already switched off the air conditioner."]
UNRELATED = ["Will you be washing the dishes?", "At 9:00 PM tonight, I will be doing my homework."]


def _sec(title, examples):
    return RuleSection(title=title, explanation=f"{title} explanation", examples=list(examples))


# ---------------------------------------------------------------- similarity

def test_the_same_teacher_sentence_matches_despite_asr_level_wording_noise():
    assert rule_sections.sentences_match(BY_THE_TIME_A[0], BY_THE_TIME_B[0])
    assert rule_sections.sentences_match(PPC_A[0], PPC_B[0])  # shorter sentence contained in the longer


def test_different_sentences_do_not_match():
    assert not rule_sections.sentences_match(PPC_A[0], UNRELATED[0])
    assert not rule_sections.sentences_match("She'll be cooking now.", "Don't call him, he'll be sleeping now.")


def test_very_short_lines_only_match_when_identical():
    assert rule_sections.sentences_match("I agree.", "I agree.")
    assert not rule_sections.sentences_match("I agree.", "I agree with you completely.")


def test_contractions_do_not_hide_the_same_sentence():
    assert rule_sections.sentences_match("I have eaten sushi.", "I've eaten sushi.")
    assert rule_sections.sentences_match("She has not finished.", "She hasn't finished.")


def test_a_one_word_difference_in_a_short_sentence_is_the_lessons_contrast_not_noise():
    """been/gone is what the lesson teaches: two sections holding the opposite example must not be merged."""
    assert not rule_sections.sentences_match("Ahmed has gone to London.", "Ahmed has been to London.")
    contrast_a = ["Ahmed has gone to London.", "He's gone to the supermarket."]
    contrast_b = ["Ahmed has been to London.", "I've been to this restaurant many times."]
    assert not rule_sections.examples_overlap(contrast_a, contrast_b)
    # ...while the same one-word wobble in a LONG sentence is transcription noise
    assert rule_sections.sentences_match(BY_THE_TIME_A[0], BY_THE_TIME_B[0])


def test_a_shared_sentence_is_only_a_hint_not_a_duplicate():
    a = ["I have eaten sushi.", "I have traveled to France before.", "My friend has seen this movie three times."]
    b = ["I've eaten sushi.", "Have you ever eaten Chinese food?", "I visited my grandma last Friday."]
    assert rule_sections.shares_an_example(a, b)
    assert not rule_sections.examples_overlap(a, b)  # 1 of 3 is a hint for a human, not a duplicate


def test_a_fragment_of_the_same_sentence_is_the_same_example():
    """Real data (lesson 2): one run kept the whole sentence, another only the phrase the teacher stressed."""
    whole = ["After entering his password, he scrolled through the new summer collection.",
             "before clicking add to cart", "After placing the order, he got an order number",
             "After James finished his work, he left."]
    fragments = ["After entering his password", "Before clicking add to cart", "After placing the order"]
    assert rule_sections.examples_overlap(whole, fragments)
    modal_whole = ["James explained he could return the item and get a refund, or he could ask to exchange the product."]
    assert rule_sections.examples_overlap(modal_whole, ["He could return the item", "He could ask for an exchange"])


def test_a_fragment_must_be_complete_and_long_enough_to_count():
    assert not rule_sections.sentences_match("I agree.", "I agree with you completely.")  # 2 words: too little
    assert not rule_sections.sentences_match("He could ask for an exchange", "He could return the item and get a refund")


def test_example_lists_overlap_when_half_of_the_smaller_list_matches():
    assert rule_sections.examples_overlap(PPC_A, PPC_B)
    assert rule_sections.examples_overlap(PPC_C, PPC_A)  # the smaller list is fully contained
    assert not rule_sections.examples_overlap(PPC_A, UNRELATED)
    assert not rule_sections.examples_overlap(PPC_A, [])  # nothing to compare is never "the same"
    assert not rule_sections.examples_overlap([], [])


def test_one_shared_example_out_of_three_is_a_different_sub_topic():
    other = [PPC_A[0], "I had lived there for years.", "They had been waiting since noon."]
    assert not rule_sections.examples_overlap(PPC_A, other)


# ---------------------------------------------------------------- clusters

def _ref(vid, examples, title="t"):
    return rule_sections.SectionRef(vid, title, "", tuple(examples))


def test_clusters_group_same_lesson_overlapping_sections_transitively():
    refs = [_ref("L18", PPC_A), _ref("L18", PPC_B), _ref("L18", PPC_C), _ref("L18", UNRELATED)]
    assert rule_sections.duplicate_clusters(refs) == [[0, 1, 2]]


def test_sections_of_different_lessons_are_never_clustered_even_with_identical_examples():
    """A teacher revisits a sub-topic in a later lesson; the cumulative card keeps both."""
    assert rule_sections.duplicate_clusters([_ref("L17", PPC_A), _ref("L18", PPC_A)]) == []


def test_legacy_sections_without_a_lesson_id_are_never_clustered():
    assert rule_sections.duplicate_clusters([_ref(None, PPC_A), _ref(None, PPC_A)]) == []


# ---------------------------------------------------------------- parsing / prompt text

def test_parse_sections_reads_back_what_the_renderer_wrote():
    html = anki._render_rule_sections([_sec("Using 'by the time'", BY_THE_TIME_A), _sec("Other", UNRELATED)], ["L17", None])
    a, b = rule_sections.parse_sections(html)
    assert (a.vid, a.title, a.examples) == ("L17", "Using 'by the time'", tuple(BY_THE_TIME_A))
    assert a.explanation == "Using 'by the time' explanation"
    assert (b.vid, b.examples) == (None, tuple(UNRELATED))


def test_the_merge_model_is_told_which_sections_came_from_this_lesson():
    refs = [_ref("L18", PPC_A, "From today"), _ref("L10", UNRELATED, "Earlier"), _ref(None, UNRELATED, "Old")]
    text = rule_sections.describe_for_merge(refs, "L18")
    assert "Section 1 [THIS lesson]: From today" in text
    assert "Section 2 [earlier lesson]: Earlier" in text
    assert "Section 3 [unknown lesson]: Old" in text
    assert "- He was very tired because he had been running." in text


# ---------------------------------------------------------------- plan_rule_updates / commit_rule_updates guards

class _FakeAnki:
    def __init__(self, notes):
        self.notes = {n["noteId"]: n for n in notes}
        self.writes = 0
        self.next_id = 9000

    def invoke(self, action, **p):
        if action == "findNotes":
            return list(self.notes)
        if action == "notesInfo":
            return [self.notes[i] for i in p["notes"]]
        if action == "updateNoteFields":
            self.writes += 1
            self.notes[p["note"]["id"]]["fields"]["Back"]["value"] = p["note"]["fields"]["Back"]
            return None
        if action == "addTags":
            for nid in p["notes"]:
                self.notes[nid]["tags"] += p["tags"].split()
            return None
        if action == "addNotes":
            spec = p["notes"][0]
            self.next_id += 1
            self.writes += 1
            self.notes[self.next_id] = {"noteId": self.next_id, "tags": list(spec["tags"]),
                                        "fields": {"Front": {"value": spec["fields"]["Front"]},
                                                   "Back": {"value": spec["fields"]["Back"]}}}
            return [self.next_id]
        raise AssertionError(action)


def _card(nid, sections, vids, front="Past Perfect Continuous"):
    back = anki._rtl_wrap(anki._render_rule_sections(sections, vids))
    return {"noteId": nid, "tags": ["rule"], "fields": {"Front": {"value": front}, "Back": {"value": back}}}


def _push(fake, rules, merge, tags):
    with patch.object(anki, "_invoke", fake.invoke), patch.object(anki, "ensure_deck"), \
            patch.object(anki, "ensure_note_type"), patch("flashcards.rule_merge.merge_rule_update", side_effect=merge):
        ops = anki.plan_rule_updates("D::Rules", rules, extra_tags=tags, log=lambda *_: None)
        return anki.commit_rule_updates("D::Rules", "Basic", ops, extra_tags=tags, log=lambda *_: None)


def _rule(examples, sub="sub"):
    return SimpleNamespace(parent_rule="Past Perfect Continuous", sub_topic=sub, examples=list(examples))


def _vids(fake, nid):
    return anki._parse_section_vids(fake.notes[nid]["fields"]["Back"]["value"])


def test_reprocessing_a_lesson_is_idempotent_and_does_not_even_call_the_model():
    fake = _FakeAnki([_card(1, [_sec("Cause", PPC_A)], ["L18"])])

    def must_not_be_called(*_a, **_k):
        raise AssertionError("a replayed lesson must not reach the merge model")

    assert _push(fake, [_rule(PPC_B)], must_not_be_called, ["vid_L18", "lesson_18"]) == (0, 0)
    assert fake.writes == 0 and _vids(fake, 1) == ["L18"]


def test_a_section_the_model_appends_that_repeats_this_lessons_examples_is_dropped():
    fake = _FakeAnki([_card(1, [_sec("Cause", PPC_A)], ["L18"])])
    # Different wording of the rule item, so the pre-merge guard cannot see the overlap...
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Past Perfect Continuous")
    # ...but the model's appended section repeats what L18 already put on the card.
    assert _push(fake, [_rule(UNRELATED)], lambda *_a, **_k: decision, ["vid_L18"]) == (0, 0)
    assert fake.writes == 0 and _vids(fake, 1) == ["L18"]


def test_a_rerun_of_a_lesson_does_not_add_a_second_set_of_sections_to_a_card_it_already_reached():
    """Guard 3: even a sub-topic whose examples differ is not appended when this lesson contributed to
    the card in an EARLIER run (a replay from a better transcript words its examples differently, so
    the example-based guards cannot see that it is the same content)."""
    fake = _FakeAnki([_card(1, [_sec("Cause", PPC_A)], ["L18"])])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Past Perfect Continuous")
    assert _push(fake, [_rule(UNRELATED)], lambda *_a, **_k: decision, ["vid_L18"]) == (0, 0)
    assert fake.writes == 0 and _vids(fake, 1) == ["L18"]


def test_several_rule_items_of_one_run_still_merge_into_the_same_card():
    """...while the items of ONE run (the card was first reached in this run) all land on the card."""
    fake = _FakeAnki([_card(1, [_sec("Old", PPC_A)], ["L10"])])

    def merge(cards, rule, log=print):
        return RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Past Perfect Continuous")

    rules = [_rule(UNRELATED, "first"), _rule(["She had never seen the sea before that day."], "second")]
    assert _push(fake, rules, merge, ["vid_L18"]) == (0, 2)
    assert _vids(fake, 1) == ["L10", "L18", "L18"]


def test_a_later_lesson_that_revisits_the_same_examples_is_kept():
    """Different lessons are never deduplicated: the card is cumulative on purpose."""
    fake = _FakeAnki([_card(1, [_sec("Cause", PPC_A)], ["L17"])])
    decision = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Past Perfect Continuous")
    assert _push(fake, [_rule(PPC_A)], lambda *_a, **_k: decision, ["vid_L18"]) == (0, 1)
    assert _vids(fake, 1) == ["L17", "L18"]


def test_overlapping_rule_items_of_one_batch_become_one_section():
    fake = _FakeAnki([])
    calls = []

    def merge(cards, rule, log=print):
        calls.append(rule.sub_topic)
        return RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="Past Perfect Continuous")

    assert _push(fake, [_rule(PPC_A, "first"), _rule(PPC_B, "second")], merge, ["vid_L18"]) == (1, 0)
    assert calls == ["first"]  # the second item never costs a model call


# ---------------------------------------------------------------- the cleanup script

def _load_script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "dedupe_rule_sections.py"
    spec = importlib.util.spec_from_file_location("dedupe_rule_sections_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_cleanup_keeps_the_copy_best_backed_by_the_transcript_and_leaves_its_html_untouched():
    script = _load_script()
    secs = [_sec("Cause (a)", PPC_A), _sec("Cause (b)", PPC_B), _sec("Other lesson", PPC_A)]
    note = _card(1, secs, ["L18", "L18", "L17"])
    note["_course_id"] = "c"
    # The transcript contains the sentences exactly as version B has them.
    transcripts = {"L18": script.normalize(" ".join(PPC_B))}
    plan = script._plan_card(note, transcripts)
    (cluster,) = plan["clusters"]
    assert cluster["keep_title"] == "Cause (b)"
    original_keeper_html = rule_sections.split_sections(note["fields"]["Back"]["value"])[1][1]

    written = {}
    with patch.object(script, "_invoke", lambda action, **p: written.update(p["note"]["fields"])):
        assert script._apply_card(note, plan)
    after = rule_sections.parse_sections(written["Back"])
    assert [(r.vid, r.title) for r in after] == [("L18", "Cause (b)"), ("L17", "Other lesson")]
    assert original_keeper_html in written["Back"]  # byte for byte
    assert written["Back"].startswith('<div dir="rtl"')


def test_cleanup_prefers_the_copy_whose_wording_the_transcript_actually_contains():
    script = _load_script()
    a = ["By the time the fridge started talking Spanish, Ali had connected it to the neighbor's Wi-Fi."] + BY_THE_TIME_A[1:]
    note = _card(1, [_sec("Other wording", BY_THE_TIME_B), _sec("As taught", a)], ["L17", "L17"])
    note["_course_id"] = "c"
    plan = script._plan_card(note, {"L17": script.normalize(" ".join(a))})
    assert plan["clusters"][0]["keep_title"] == "As taught"


def test_cleanup_prefers_the_copy_that_sounds_like_the_teacher_when_examples_cannot_decide():
    """Captions garble English, so example grounding is 0 for every copy; the Arabic explanation is
    then compared with what the teacher actually said (colloquial wording beats a textbook paraphrase)."""
    script = _load_script()
    textbook = RuleSection(title="Formal", explanation="\u064a\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a \u0627\u0644\u062a\u0627\u0645 \u0644\u0644\u062a\u0639\u0628\u064a\u0631 \u0639\u0646 \u062d\u062f\u062b", examples=PPC_A)
    spoken = RuleSection(title="Colloquial", explanation="\u0628\u0646\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a \u0627\u0644\u062a\u0627\u0645 \u0644\u0645\u0627 \u0646\u062d\u0643\u064a \u0639\u0646 \u0633\u0628\u0628", examples=PPC_A)
    note = _card(1, [textbook, spoken], ["L18", "L18"])
    note["_course_id"] = "c"
    teacher_said = "\u0628\u0646\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a \u0627\u0644\u062a\u0627\u0645 \u0644\u0645\u0627 \u0646\u062d\u0643\u064a \u0639\u0646 \u0633\u0628\u0628 \u062d\u0635\u0644"
    plan = script._plan_card(note, {"L18": script.normalize(teacher_said)})
    assert plan["clusters"][0]["keep_title"] == "Colloquial"


def test_cleanup_moves_teacher_examples_that_only_a_removed_copy_had_into_the_kept_copy():
    script = _load_script()
    kept = RuleSection(title="Kept", explanation="\u0628\u0646\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a", examples=PPC_C)
    removed = RuleSection(title="Removed", explanation="\u064a\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a", examples=PPC_A)
    other = RuleSection(title="Removed 2", explanation="\u064a\u0633\u062a\u062e\u062f\u0645", examples=PPC_B)
    note = _card(1, [removed, kept, other], ["L18", "L18", "L18"])
    note["_course_id"] = "c"
    plan = script._plan_card(note, {"L18": script.normalize("\u0628\u0646\u0633\u062a\u062e\u062f\u0645 \u0627\u0644\u0645\u0627\u0636\u064a")})
    (cluster,) = plan["clusters"]
    assert cluster["keep_title"] == "Kept"
    # the two spellings of the same sentence collapse to the longer, more complete one
    assert cluster["carry_examples"] == [PPC_B[0]]

    written = {}
    with patch.object(script, "_invoke", lambda action, **p: written.update(p["note"]["fields"])):
        assert script._apply_card(note, plan)
    (only,) = rule_sections.parse_sections(written["Back"])
    assert only.title == "Kept" and only.explanation == kept.explanation  # the explanation is never touched
    assert only.examples == tuple(PPC_C) + (PPC_B[0],)


def test_cleanup_reports_nothing_for_a_card_without_duplicates():
    script = _load_script()
    note = _card(1, [_sec("A", PPC_A), _sec("B", UNRELATED)], ["L18", "L18"])
    note["_course_id"] = "c"
    assert script._plan_card(note, {}) is None


def test_cleanup_skips_a_card_that_changed_since_the_plan_was_made():
    script = _load_script()
    note = _card(1, [_sec("Cause (a)", PPC_A), _sec("Cause (b)", PPC_B)], ["L18", "L18"])
    note["_course_id"] = "c"
    plan = script._plan_card(note, {"L18": ""})
    plan["clusters"][0]["sections"].append({"title": "vanished", "index": 9, "examples": 0, "grounded": 0, "explanation": ""})
    with patch.object(script, "_invoke", side_effect=AssertionError("must not write")):
        assert not script._apply_card(note, plan)
