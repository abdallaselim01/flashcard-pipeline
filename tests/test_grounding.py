from flashcards.extractor import VocabItem
from flashcards.grounding import ground_items, normalize

TRANSCRIPT = "&rlm;Café مقهي وخد بالك موظف الاستعلامات او الكونسير ده الشخص اللي بيساعدك تحجز مطاعم [ضحك] نزل مكان رخيص بتسكن فيه سكب القهوه"


def _item(term, meaning, source, category="vocabulary"):
    return VocabItem(term=term, meaning=meaning, meaning_source=source, category=category)


def test_normalize_ignores_spelling_variants():
    assert normalize("مقهى") == normalize("مقهي")
    assert normalize("الاستعلامات") == normalize("الإستعلامات")
    assert normalize("مدرسة") == normalize("مدرسه")
    assert normalize("&rlm;Café  مقهى.") == "café مقهي"


def test_verified_when_source_in_transcript_and_meaning_only_respelled():
    it = _item("cafe", "مقهى", "مقهي")
    stats = ground_items([it], TRANSCRIPT)
    assert it.meaning_status == "verified" and it.meaning == "مقهى"
    assert stats["verified"] == 1 and stats["unverified"] == 0


def test_verb_form_change_is_left_to_the_model_to_judge():
    it = _item("spill", "\u064a\u0633\u0643\u0628", "\u0633\u0643\u0628")  # past -> present: a linguistic call, not a string identity
    ground_items([it], TRANSCRIPT)
    assert it.meaning_status == "reworded" and it.meaning == "\u064a\u0633\u0643\u0628"


def test_reworded_keeps_model_meaning_never_raw_caption():
    it = _item("concierge", "موظف الاستقبال (يساعد الضيوف)", "موظف الاستعلامات")
    ground_items([it], TRANSCRIPT)
    assert it.meaning_status == "reworded"
    assert it.meaning == "موظف الاستقبال (يساعد الضيوف)"  # correctly spelled model text stays


def test_unverified_when_source_not_in_transcript():
    it = _item("hostel", "بيت شباب", "بيت شباب")
    stats = ground_items([it], TRANSCRIPT)
    assert it.meaning_status == "unverified"
    assert stats["unverified_terms"] == ["hostel"]


def test_partial_word_does_not_count_as_match():
    it = _item("x", "مقه", "مقه")
    ground_items([it], TRANSCRIPT)
    assert it.meaning_status == "unverified"


def test_empty_source_is_unverified_and_differences_are_skipped():
    a = _item("a", "شيء", "")
    b = _item("bake vs. roast", "x", "x", category="differences")
    ground_items([a, b], TRANSCRIPT)
    assert a.meaning_status == "unverified"
    assert b.meaning_status == ""

# --- regression: "throw out" -> teacher said "يطرد أو يرمي برة", the model wrote "بالخارج" and it passed as verified
THROW = "\u0641\u0639\u0644 \u0645\u0631\u0643\u0628 throw out \u064a\u0639\u0646\u064a \u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0631\u0629"
THROW_SRC = "\u064a\u0639\u0646\u064a \u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0631\u0629"


def test_formal_word_swapped_for_the_teachers_colloquial_one_is_reworded():
    it = _item("throw out", "\u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0627\u0644\u062e\u0627\u0631\u062c", THROW_SRC)
    ground_items([it], THROW)
    assert it.meaning_status == "reworded"


def test_the_teachers_exact_words_stay_verified():
    it = _item("throw out", "\u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0631\u0629", THROW_SRC)
    ground_items([it], THROW)
    assert it.meaning_status == "verified"


def test_a_quote_that_is_not_a_literal_excerpt_is_not_guessed_at_it_goes_to_the_model():
    # the meaning's words DO occur in the transcript, but the model's `meaning_source` is not an excerpt of it:
    # code no longer decides that by similarity search -- the item is 'unverified' and meaning_repair judges it
    it = _item("throw out", "\u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0631\u0629", "\u0643\u0644\u0627\u0645 \u0645\u0634 \u0645\u0648\u062c\u0648\u062f \u0641\u064a \u0627\u0644\u062a\u0641\u0631\u064a\u063a")
    ground_items([it], THROW)
    assert it.meaning_status == "unverified"
