"""Regression tests for the card-quality fixes: inflection-tolerant dedup keys, instructor
examples (grounded against the transcript), per-word glosses on differences cards, and the
parse/re-render round trip used by scripts/audit_cards.py."""
import pytest

from flashcards.anki import _format_back
from flashcards.cardedit import parse_back, roundtrip_ok
from flashcards.extractor import ComparePart, TeacherExample, VocabItem
from flashcards.grounding import ground_teacher_examples
from flashcards.termkey import sentence_contains_term, terms_match


@pytest.mark.parametrize("a,b", [
    ("cried with joy", "cry with joy"),
    ("convinced", "convince"),
    ("spices", "spice"),
    ("wishlist", "wish list"),
    ("acting as", "act as"),
    ("lost his temper", "lose one's temper"),
    ("café", "cafe"),
])
def test_same_expression_matches(a, b):
    assert terms_match(a, b)


@pytest.mark.parametrize("a,b", [("suit", "suite"), ("bed", "bee"), ("cry with joy", "cry with fear")])
def test_different_words_do_not_match(a, b):
    assert not terms_match(a, b)


def test_sentence_must_contain_term():
    assert sentence_contains_term("Sarah had to burn the midnight oil.", "burn the midnight oil")
    assert sentence_contains_term("She lost her temper.", "lose one's temper")
    assert not sentence_contains_term("The phone is ringing.", "burn the midnight oil")


TRANSCRIPT = "تعال نشوف بنستخدمه ازاي ساره تو برن ميد نايت فيش هورك كان على ساره ان تسهر"


def _item(**kw):
    return VocabItem(term="burn the midnight oil", meaning="يسهر", category="vocabulary", **kw)


def test_teacher_example_kept_only_when_grounded_and_about_term():
    it = _item(teacher_examples=[
        TeacherExample(sentence="Sarah had to burn the midnight oil to finish her homework.",
                       source="ساره تو برن ميد نايت فيش هورك"),                      # real excerpt
        TeacherExample(sentence="Sarah had to burn the midnight oil.", source="نص غير موجود في الحلقة"),  # invented source
        TeacherExample(sentence="It is raining today.", source="ساره تو برن ميد نايت"),  # not about the term
    ])
    stats = ground_teacher_examples([it], TRANSCRIPT)
    assert [e.sentence for e in it.teacher_examples] == ["Sarah had to burn the midnight oil to finish her homework."]
    assert stats["kept"] == 1 and stats["dropped"] == 2


def test_story_sentence_is_not_repeated_as_teacher_example():
    it = _item(example="Sarah had to burn the midnight oil.", teacher_examples=[
        TeacherExample(sentence="Sarah had to burn the midnight oil.", source="ساره تو برن ميد نايت")])
    ground_teacher_examples([it], TRANSCRIPT)
    assert it.teacher_examples == []


def test_differences_gloss_missing_is_reported():
    it = VocabItem(term="herb vs. spice", meaning="", category="differences",
                   compare=[ComparePart(term="herb", definition="x", gloss="عشبة"),
                            ComparePart(term="spice", definition="y")])
    assert ground_teacher_examples([it], TRANSCRIPT)["missing_gloss"] == ["herb vs. spice"]


def test_back_renders_gloss_and_all_examples():
    it = VocabItem(term="herb vs. spice", meaning="", category="differences",
                   compare=[ComparePart(term="herb", gloss="عشبة", definition="تأتي من الأوراق"),
                            ComparePart(term="spice", gloss="تابل", definition="تأتي من البذور")],
                   example="Emma noticed a row of herbs.",
                   teacher_examples=[TeacherExample(sentence="I added herbs.")])
    html = _format_back(it, "[sound:a.mp3]", ["[sound:b.mp3]"])
    assert "<b>عشبة</b>" in html and "<b>تابل</b>" in html
    assert html.count('class="vocab-example"') == 2 and "Examples" in html


def test_parse_back_round_trips_new_layout():
    it = VocabItem(term="burn the midnight oil", meaning="يسهر", category="vocabulary", notes="ملاحظة",
                   example="Sarah had to burn the midnight oil.",
                   teacher_examples=[TeacherExample(sentence="Were you burning the midnight oil again?")])
    html = _format_back(it, "[sound:a.mp3]", ["[sound:b.mp3]"])
    assert roundtrip_ok(html, "burn the midnight oil", "vocabulary")
    parsed, ex_tag, t_tags = parse_back(html, "burn the midnight oil", "vocabulary")
    assert parsed.example.startswith("Sarah") and ex_tag == "[sound:a.mp3]"
    assert [e.sentence for e in parsed.teacher_examples] == ["Were you burning the midnight oil again?"]
    assert t_tags == ["[sound:b.mp3]"]

def test_gloss_echo_is_stripped_from_definition_start():
    from flashcards.grounding import strip_gloss_echo
    assert strip_gloss_echo("يقلم", "يُقلم - قطع الأغصان الميتة") == "قطع الأغصان الميتة"
    assert strip_gloss_echo("يهذب / يقص الأطراف", "يهذب أو يقص الأطراف - قطع بغرض التحسين") == "قطع بغرض التحسين"
    # a definition that does not start with the gloss's own words is left alone
    assert strip_gloss_echo("عشبة", "تأتي من الأجزاء الخضراء - وتستخدم طازجة") == "تأتي من الأجزاء الخضراء - وتستخدم طازجة"
    assert strip_gloss_echo("", "يقلم - قطع") == "يقلم - قطع"


def test_term_takes_the_storys_spelling():
    from flashcards.grounding import align_terms_with_story
    story = "The moonlight shone on wild grass and a broken flower bed. Check-in was easy."
    items = [VocabItem(term="flowerbed", meaning="x", category="vocabulary"),
             VocabItem(term="check in", meaning="y", category="vocabulary"),
             VocabItem(term="grass", meaning="z", category="vocabulary")]
    changed = align_terms_with_story(items, story)
    assert [i.term for i in items] == ["flower bed", "check-in", "grass"]
    assert ("flowerbed", "flower bed") in changed
