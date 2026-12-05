"""Offline checks for the roots fix (no network, no pytest): model text never reaches a rule card; escapes repaired at the boundary."""
import os
import sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from unittest.mock import patch
from flashcards import anki, rule_sections, single_extract as se
from flashcards.extractor import RuleItem
from flashcards.rule_merge import RuleMergeDecision, RuleSection

BS = "\\"
VID = "NEWLESSON01"
TAGS = ["vid_" + VID]

def notes_fake(cards):
    def invoke(action, **p):
        if action == "findNotes": return [c["noteId"] for c in cards]
        if action == "notesInfo": return cards
        raise AssertionError("unexpected AnkiConnect call: " + action)
    return invoke

def plan(cards, rules, decision=None):
    ctx = [patch.object(anki, "_invoke", notes_fake(cards))]
    if decision is not None:
        ctx.append(patch("flashcards.rule_merge.merge_rule_update", side_effect=decision if isinstance(decision, list) else [decision]))
    for c in ctx: c.start()
    try: return anki.plan_rule_updates("D::Rules", rules, extra_tags=TAGS, log=lambda *_: None)
    finally:
        for c in ctx: c.stop()

def rule(sub, expl, parent="Participles"):
    return RuleItem(parent_rule=parent, sub_topic=sub, explanation=expl, examples=[])

passed = 0
def ok(cond, msg):
    global passed
    assert cond, "FAIL: " + msg
    passed += 1

# 1. escapes repaired at the boundary where model text enters the code
d = {"words": [], "differences": [], "idiom": None, "story": ["A" + BS + "n" + BS + "nB"], "story_title": "T",
     "rules": [{"parent_rule": "P", "sub_topic": "S", "paragraphs": ["x" + BS + "n" + BS + "ny", "\u00bb Hi there."]}]}
out = se.to_outcome("m", d)
ok(BS not in out.rules[0].explanation and "\n\n" in out.rules[0].explanation, "rule explanation unescaped")
ok(BS not in out.story_text, "story unescaped")

# 2. first card: no model call at all, title = parent rule, section text = the extracted rule, stamped with the lesson
r1 = rule("Adjectives from verbs", "p1\n\n\u00bb A painted wall.\n\np2")
with patch("flashcards.rule_merge.make_client", side_effect=AssertionError("model must not be called")):
    ops = plan([], [r1])
ok([o["kind"] for o in ops] == ["create"] and ops[0]["title"] == "Participles", "create without model, title from parent rule")
ok(BS not in ops[0]["back_html"] and rule_sections.parse_sections(ops[0]["back_html"])[0].vid == VID, "clean + stamped")

# 3. matched: the model's decision carries NO text; existing sections stay byte for byte; new section = extracted rule
old = anki._rtl_wrap(anki._render_rule_sections([RuleSection(title="Old A", explanation="a\n\n\u00bb Old sentence one.", examples=[]),
                                                  RuleSection(title="Old B", explanation="b", examples=[])], ["OLD1AAAAAAA", "OLD2BBBBBBB"]))
card = {"noteId": 7, "tags": ["rule"], "fields": {"Front": {"value": "Participles"}, "Back": {"value": old}}}
dec = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Participles", add_section=True)
r2 = rule("New part", "new explanation\n\n\u00bb A broken window.")
ops = plan([card], [r2], dec)
ok(len(ops) == 1 and ops[0]["kind"] == "update" and ops[0]["note_id"] == 7, "update planned")
nb = ops[0]["back_html"]
inner_old = old[len('<div dir="rtl" style="unicode-bidi:isolate;">'):-len("</div>")]
ok(inner_old in nb, "existing sections byte for byte")
refs = rule_sections.parse_sections(nb)
ok([x.vid for x in refs] == ["OLD1AAAAAAA", "OLD2BBBBBBB", VID] and refs[2].title == "New part", "vids and new section title")
ok("new explanation" in refs[2].explanation and "A broken window." in refs[2].examples, "new section text is the extracted rule")

# 4. add_section False -> nothing written
ok(plan([card], [rule("Again", "zzz")], RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Participles", add_section=False)) == [], "add_section false leaves card")

# 5. a card this lesson already contributed to before this run is closed to it
done = anki._rtl_wrap(anki._render_rule_sections([RuleSection(title="X", explanation="x", examples=["Seen one."])], [VID]))
card2 = {"noteId": 8, "tags": ["rule"], "fields": {"Front": {"value": "Participles"}, "Back": {"value": done}}}
ok(plan([card2], [rule("Y", "y\n\n\u00bb Different sentence entirely.")], RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Participles")) == [], "preexisting lesson card closed")

# 6. two rules of one lesson: second folds into the first's pending create
dec2 = RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Participles", add_section=True)
ops = plan([], [rule("One", "one\n\n\u00bb Sentence alpha here."), rule("Two", "two\n\n\u00bb Sentence beta there.")], [RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="Participles"), dec2])
ok(len(ops) == 1 and ops[0]["kind"] == "create" and len(rule_sections.parse_sections(ops[0]["back_html"])) == 2, "second rule folded into pending create")

# 7. an escaped title from the model is repaired
dec3 = RuleMergeDecision(is_new_rule=True, matched_card_index=-1, rule_title="Past" + BS + "nPerfect")
ops = plan([card], [rule("Z", "z", parent="Past")], dec3)
ok(BS not in ops[0]["title"], "model title unescaped")

# 8. a matched card keeps its own title whatever the model returns
ops = plan([card], [rule("Q", "q\n\n\u00bb Totally new sentence here.")], RuleMergeDecision(is_new_rule=False, matched_card_index=0, rule_title="Some Other Name", add_section=True))
ok(len(ops) == 1 and ops[0]["title"] == "Participles", "matched card keeps its title")

# 9. the extraction prompt and the recall check define "taught in the Story" identically (one shared clause)
from flashcards import recall as _rc
from flashcards.taught import STORY_ATTENTION as _A
ok(_A in se.SYSTEM and _A in _rc.RECALL_SYSTEM, "one shared definition of taught")

print(f"test_roots_fix: {passed} checks passed")
