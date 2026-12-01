"""Code-side helpers of gloss selection: where an excerpt sits in the transcript, and which of his words a meaning dropped."""
from flashcards.grounding import find_phrase, locate, normalize


def test_find_phrase_gives_the_position_so_statements_can_be_ordered():
    hay = normalize("a b جهاز ثم طيار قال")
    assert 0 < find_phrase(hay, normalize("جهاز")) < find_phrase(hay, normalize("طيار"))
    assert find_phrase(hay, normalize("غير موجود")) == -1
    assert find_phrase(hay, "") == -1


def test_find_phrase_keeps_the_clitic_tolerance_of_contains_phrase():
    assert find_phrase(normalize("قال الطيار للركاب"), normalize("طيار")) >= 0


def test_locate_copies_his_own_words_from_the_transcript():
    t = "Garden, الحديقة بتاعة البيت الكبير.\nثم We're late, يعني إحنا اتأخرنا،\nخلاص. بعدها قال الطيار"
    assert locate(t, "الحديقة بتاعة البيت الكبير") == "الحديقة بتاعة البيت الكبير"        # punctuation around it trimmed
    assert locate(t, "إحنا اتأخرنا، خلاص") == "إحنا اتأخرنا،\nخلاص".replace("\n", " ")   # lines joined
    assert locate(t, "طيار") == "الطيار"                                          # his word, with his article
    assert locate(t, "الحديقة بتاعة البيت الصغير") is None                           # a changed word is not an excerpt
    assert locate(t, "") is None
