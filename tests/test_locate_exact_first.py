"""locate() returns the words the instructor actually said, not an earlier word that differs only by a prefix."""
from flashcards.grounding import locate

TRANSCRIPT = "\u062a\u0645\u0634\u064a \u0641\u0639\u0644 \u0628\u0645\u0639\u0646\u0649 \u064a\u062f\u0641\u0639 \u0648\u0628\u0639\u062f\u064a\u0646 already \u064a\u0639\u0646\u064a \u0628\u0627\u0644\u0641\u0639\u0644 \u0648distract"


def test_an_exact_match_later_in_the_transcript_beats_an_earlier_prefix_variant():
    assert locate(TRANSCRIPT, "\u0628\u0627\u0644\u0641\u0639\u0644") == "\u0628\u0627\u0644\u0641\u0639\u0644"


def test_a_prefix_variant_is_still_accepted_when_no_exact_match_exists():
    assert locate("\u0643\u0644\u0645\u0629 already \u064a\u0639\u0646\u064a \u0641\u0639\u0644", "\u0628\u0627\u0644\u0641\u0639\u0644") == "\u0641\u0639\u0644"
