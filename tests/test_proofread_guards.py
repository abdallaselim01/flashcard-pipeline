from flashcards.grounding import inflection_ok, orthography_only, term_respelling_only
from flashcards.proofread import guard


def _card(term="x", meaning="", notes="", compare=None):
    return {"term": term, "meaning": meaning, "notes": notes, "compare": compare or []}


def test_orthography_fixes_from_the_reported_cards_are_accepted():
    assert orthography_only("بطريقه دراميه", "بطريقة درامية")   # ة vs ه
    assert orthography_only("الاستعلامات", "الاستعلامات")
    assert orthography_only("مقهي", "مقهى")                       # ى vs ي
    assert orthography_only("اكثر", "أكثر")                        # hamza


def test_orthography_check_rejects_growth_but_not_a_same_shape_word_swap():
    # Adding a whole clause is a scope violation code CAN catch (word count changes).
    assert not orthography_only("بطريقه دراميه", "بطريقة مسرحية كاملة تماما")
    # A same-shape single-word swap is NOT arbitrated by code -- see grounding.py's docstring:
    # only the model can tell "spelling fix" from "different real word" apart here.
    assert orthography_only("بطريقه دراميه", "بطريقة مسرحية")


def test_inflection_allows_same_word_count_edits_including_a_different_word():
    assert inflection_ok("سكب", "يسكب")
    assert inflection_ok("فتح", "يفتح")
    assert inflection_ok("سكب", "رمى")          # left to the model, not code -- see docstring
    assert not inflection_ok("سكب", "يسكب الماء")   # extra word: a scope violation code catches


def test_term_respelling_only_spacing_and_hyphens():
    assert term_respelling_only("mark down", "markdown")
    assert term_respelling_only("check in", "check-in")
    assert not term_respelling_only("mark down", "discount")


def test_guard_accepts_same_shape_meaning_edits_and_rejects_scope_creep():
    old = _card("spill", "سكب", "")
    acc, rej = guard(old, _card("spill", "يسكب", ""), fix_terms=False)
    assert acc["meaning"] == "يسكب" and not rej
    # word-count growth (elaboration disguised as a fix) is still rejected
    acc, rej = guard(old, _card("spill", "يسكب على الأرض بسرعة", ""), fix_terms=False)
    assert acc["meaning"] == "سكب" and rej


def test_guard_fixes_compare_terms_and_definitions():
    old = _card("discount vs. mark down", compare=[
        {"term": "discount", "definition": "تخفيض"}, {"term": "mark down", "definition": "تخفيض دائم"}])
    new = _card("discount vs. markdown", compare=[
        {"term": "discount", "definition": "تخفيض"}, {"term": "markdown", "definition": "تخفيض دائم"}])
    acc, rej = guard(old, new, fix_terms=True)
    assert acc["compare"][1]["term"] == "markdown" and not rej


def test_terms_are_untouched_when_term_fixing_is_disabled():
    acc, rej = guard(_card("mark down", "x"), _card("markdown", "x"), fix_terms=False)
    assert acc["term"] == "mark down"