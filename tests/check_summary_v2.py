import os
import sys, types as _t, re
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from flashcards import single_extract as se, anki, review, audit

# ---- fake model: returns a canned Lesson, no network ----
def Ex(s): return se.Ex(sentence=s)
lesson = se.Lesson(
    story_title="A Cooking Lesson", story=["Tom went to the market.", "He bought bread."],
    words=[se.Word(term="bake", meaning="يخبز / يشوي", note="", examples=[Ex("I bake bread.")])],
    differences=[
        se.Diff(words=["chop", "slice"], blocks=[
            se.Block(word="", paragraphs=["الكلمتين دول قريبين من بعض"]),
            se.Block(word="chop", paragraphs=["يقطع حتت صغيرة", "\u00bb Chop the onions.", "ده معناه حتت مش منتظمة"]),
            se.Block(word="slice", paragraphs=["يقطع شرايح", "\u00bb Slice the bread."]),
            se.Block(word="", paragraphs=["الخلاصة: الشكل هو الفرق"]),
            se.Block(word="empty", paragraphs=["", "  "]),
        ]),
    ],
    idiom=None,
    rules=[se.Rule(parent_rule="Present Perfect", sub_topic="been vs gone",
                   paragraphs=["بنستخدم been لما الشخص رجع", "\u00bb She has been to Paris.", "ومعناها إنها زارت وجت"])],
)

class FakeResp:
    def __init__(s): s.parsed = lesson; s.text = lesson.model_dump_json(); s.usage_metadata = None; s.candidates = []
class FakeModels:
    calls = []
    def generate_content(s, model, contents, config):
        FakeModels.calls.append((model, contents, config)); return FakeResp()
class FakeClient: models = FakeModels()

se.make_client = lambda: FakeClient()
se._get_models = lambda course: ['fake-model']
se.call_chain = lambda models, attempt, log, label: (models[0], attempt(models[0]))
saved = {}
audit.save = lambda name, obj=None, *a, **k: saved.__setitem__(name, obj)
audit.event = lambda *a, **k: None

transcript = "line one\n\nline two\n  \nline three"
out = se.extract_single(object(), "t", transcript, log=lambda *a: None)

# ---- request shape ----
model, contents, cfg = FakeModels.calls[0]
assert contents == "line one\nline two\nline three", contents          # plain lines, no [n] numbering
assert not re.search(r"\[\d+\]", contents)
assert len(FakeModels.calls) == 1                                       # one call: no repair stage
assert cfg.response_schema is se.Lesson
print("request OK: 1 call, plain transcript, no numbering")

# ---- outcome ----
by = {i.term: i for i in out.items}
assert set(by) == {"bake", "chop vs. slice"}, set(by)
d = by["chop vs. slice"]
assert d.category == "differences" and d.meaning == ""
assert [(c.term, c.definition.count("\n\n") + 1) for c in d.compare] == [("", 1), ("chop", 3), ("slice", 2), ("", 1)], [(c.term, c.definition) for c in d.compare]
assert [e.sentence for e in d.teacher_examples] == ["Chop the onions.", "Slice the bread."]
assert by["bake"].meaning == "يخبز / يشوي"
r = out.rules[0]
assert r.examples == ["She has been to Paris."] and r.explanation.count("\n\n") == 2
assert out.story_text == "Tom went to the market.\n\nHe bought bread."
print("outcome OK:", d.term, [c.term or "(general)" for c in d.compare], d.teacher_examples and [e.sentence for e in d.teacher_examples])

# ---- rendering ----
tags = ["[sound:ex1.mp3]", "[sound:ex2.mp3]"]
html = anki._format_back(d, "", tags)
rows = re.findall(r'<div class="vocab-compare-row">', html)
assert len(rows) == 4, len(rows)
assert html.count("vocab-compare-term") == 2
assert 'style="display:none"' not in html
assert html.index("ex1.mp3") < html.index("Slice the bread") and html.index("ex1.mp3") > html.index("Chop the onions")
assert html.index("ex2.mp3") > html.index("Slice the bread")
assert html.count("<audio") == 2
# order: general, chop(term), its examples, slice(term), general
i_gen1 = html.index("قريبين"); i_chop = html.index(">chop<") if ">chop<" in html else html.index("chop</span>")
i_slice = html.index("slice</span>"); i_gen2 = html.index("الخلاصة")
assert i_gen1 < i_chop < i_slice < i_gen2
print("render OK: 4 blocks (2 with word, 2 general), audio per example in order, no hidden rows")

# ---- review.py compatibility ----
found = review._COMPARE_ROW.findall(html)
assert [re.sub("<[^>]+>", "", t).strip() for t, _d in found] == ["chop", "slice"], found
assert "Chop the onions" in found[0][1] and "Slice the bread" not in found[0][1], found[0][1]
assert "Slice the bread" in found[1][1] and "الخلاصة" not in found[1][1]
fm = review._fallback_meaning(html)
assert fm.startswith("chop:") and "\nslice:" in fm, fm
print("review.py OK: rows parsed =", [re.sub('<[^>]+>', '', t).strip() for t, _d in found])

# old-markup compatibility (a card the old renderer made: flex rows, no body)
old = anki._rtl_wrap('<div class="vocab-back">' + "".join(
    '<div class="vocab-compare-row">'
    f'<span class="vocab-compare-term">{anki._isolate_ltr_runs(w)}</span>'
    f'<span class="vocab-compare-def">{anki._isolate_ltr_runs(m)}</span></div>' for w, m in (("discount", "خصم"), ("mark down", "تخفيض"))) + '<div class="vocab-example">x</div></div>')
oldrows = review._COMPARE_ROW.findall(old)
assert len(oldrows) == 2, oldrows
print("review.py old markup OK:", len(oldrows), "rows")

# ---- rule body render (unchanged path) ----
rh = anki._render_explanation_paragraphs(r.explanation)
assert 'class="rule-ex"' in rh and "She has been to Paris" in rh
print("rule render OK")

# ---- prompt invariants ----
assert len(re.findall("[\u0600-\u06FF]", se.SYSTEM)) == 0
schema_txt = str(se.Lesson.model_json_schema())
assert len(re.findall("[\u0600-\u06FF]", schema_txt)) == 0
print("prompt/schema: 0 Arabic chars")
print("ALL OFFLINE CHECKS PASSED")



# ---- bold labels (added) ----
bh = anki._render_body("**label one:** بنحذف الفعل مع <x>\n\n\u00bb I ate an apple\n\nplain paragraph with ** stray\n\n**English label** and text")
assert '<strong><span dir="ltr">label one</span>:</strong>' in bh, bh
assert "<strong>English label</strong>" in bh, bh
assert "<strong>" not in bh.split("rule-ex")[1].split("</div>")[0]          # example box untouched
assert "** stray" in bh                                                       # unbalanced ** left as is
assert bh.count("<strong>") == 2
assert "**" in bh and bh.count("**") == 1
assert "\u00bb" in se.SYSTEM and "wrapped in ** **" in se.SYSTEM
assert len(re.findall("[\u0600-\u06FF]", se.SYSTEM)) == 0
print("bold OK")


# ---- story title + inline English block (added) ----
t3 = "\u0643\u0648\u0631\u0633 \u0627\u0647\u0645 : \u0627\u0644\u0625\u0633\u0642\u0627\u0637 : \u0643\u0644\u0645\u0627\u062a \u0627\u0644\u0648\u0635\u0641\u0627\u062a"
assert anki._story_front_title(t3) == "\u0627\u0644\u0625\u0633\u0642\u0627\u0637 : \u0643\u0644\u0645\u0627\u062a \u0627\u0644\u0648\u0635\u0641\u0627\u062a", anki._story_front_title(t3)
assert anki._story_front_title("A : B") == "A : B" and anki._story_front_title("Plain title") == "Plain title" and anki._story_front_title("") == ""
assert "span[dir=ltr]" in anki._NOTE_TYPE_CSS and "inline-block" in anki._NOTE_TYPE_CSS
print("story title + css OK")


# ---- story title from content + dedupe by lesson (added) ----
assert out.story_title == "A Cooking Lesson", out.story_title
calls = []
state = {"fronts": set(), "tagged": False}
def fake_invoke(action, **p):
    calls.append((action, p))
    if action == "findNotes": return [1] if state["tagged"] else []
    if action == "addNotes": return [123]
    return None
anki._invoke = fake_invoke
anki.ensure_deck = lambda *a, **k: None; anki.ensure_note_type = lambda *a, **k: None
anki._store_audio = lambda *a, **k: ""
anki.get_existing_fronts = lambda deck: set(state["fronts"])
def push(title, tags=("vid__abc",), lesson="long course : topic : lesson name"):
    calls.clear()
    ok = anki.push_story_card("D::Stories", "NT", lesson, "Tom went home.\n\nHe slept.", extra_tags=list(tags), story_title=title, log=lambda *a: None)
    added = [p["notes"][0]["fields"]["Front"] for a, p in calls if a == "addNotes"]
    return ok, added
ok, added = push("A Cooking Lesson");              assert ok and added == ["\U0001F4D6 A Cooking Lesson"], added
state["fronts"] = {"\U0001F4D6 a cooking lesson"}
ok, added = push("A Cooking Lesson");              assert ok and added == ["\U0001F4D6 A Cooking Lesson (2)"], added   # other lesson, same title
state["fronts"].add("\U0001F4D6 a cooking lesson (2)")
ok, added = push("A Cooking Lesson");              assert added == ["\U0001F4D6 A Cooking Lesson (3)"], added
state["tagged"] = True
ok, added = push("Anything");                      assert (not ok) and added == [], (ok, added)                         # same lesson already there
state["tagged"] = False; state["fronts"] = set()
ok, added = push("", tags=("lesson_1",), lesson="x : y : z"); assert ok and added == ["\U0001F4D6 y : z"], added         # no title -> lesson-title fallback
print("story title + dedupe by lesson OK")
