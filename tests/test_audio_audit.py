"""audio_audit: the deterministic evidence checks (term said? taught elsewhere?) the card scripts rely on."""
from flashcards.audio_audit import term_status

LINES = ["Vegetable garden \u062d\u062f\u064a\u0642\u0629 \u062e\u0636\u0627\u0631.", "Flowerbed \u0623\u062d\u0648\u0627\u0636 \u0632\u0647\u0648\u0631.", "The moonlight shone on wild grass."]
LESSON16 = ["Laundry.", '"Laundry time!" she cheered.', "Feed pets", '"I\'ll do the fun jobs like feeding the pets."']


def test_a_term_the_teacher_never_said_is_absent():
    assert term_status("vegetable patch", LINES) == "absent"
    assert term_status("vegetable garden", LINES) == "said"


def test_a_compound_spelled_with_or_without_a_space_is_the_same_word():
    assert term_status("flower bed", LINES) == "said"   # the transcript writes "Flowerbed", the card follows the story
    assert term_status("shine", LINES) == "said"        # inflected form ("shone")


def test_a_term_is_absent_only_when_one_of_its_words_never_occurs_in_the_lesson():
    assert term_status("feed pets", LESSON16) == "said"
    assert term_status("feed the animals", LESSON16) == "absent"   # "animals" is never said: the term changed his words
    assert term_status("do the laundry", LESSON16) == "split"       # both words are taught, on separate lines: not an error
    assert term_status("minced meat", ["Chop the onions."]) == "absent"


def test_a_term_with_alternatives_is_judged_by_its_best_alternative_not_by_the_slash():
    lines = ["Login: \u062a\u0633\u062c\u064a\u0644 \u0627\u0644\u062f\u062e\u0648\u0644.", "\u064a\u0628\u0642\u0649 log in \u0628\u064a\u0646\u0647\u0645 \u0645\u0633\u0627\u0641\u0629\u060c \u0648\u062f\u0647 \u0641\u0639\u0644 \u0645\u0631\u0643\u0628."]
    assert term_status("log in / login", lines) == "said"                       # either form said -> said
    assert term_status("log in / login", ["Chop the onions."]) == "absent"       # neither form said -> still absent
    assert term_status("minced meat / mince", ["Chop the onions."]) == "absent"