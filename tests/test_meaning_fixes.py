"""The guards of scripts/apply_meaning_fixes.py: a meaning fix is applied only when it is the teacher's
own words and the card is still what was judged."""
import importlib.util
from pathlib import Path

import pytest

from flashcards.audio_audit import meaning_alternatives, ungrounded_alternatives

TRANSCRIPT = "\n".join([
    "cash | نقد، فلوس كاش.",
    "and Ali paid in cash ودفع علي نقداً،",
    "Counter | يعني الكاونتر أو الشباك.",
    "Hang | يعلق.",
])


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "apply_meaning_fixes.py"
    spec = importlib.util.spec_from_file_location("apply_meaning_fixes_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _decision(**kw):
    d = {"note_id": 1, "card": "cash", "expect_old": "نقد / نقود كاش", "new": "نقد / فلوس كاش"}
    d.update(kw)
    return d


def test_alternatives_split_on_slash_or_comma_and_the_arabic_or():
    assert meaning_alternatives("نقد / فلوس كاش") == ["نقد", "فلوس كاش"]
    assert meaning_alternatives("يقود أو يرشد") == ["يقود", "يرشد"]
    assert meaning_alternatives("حلوى، وهي كلمة عامة") == ["حلوى", "وهي كلمة عامة"]
    assert meaning_alternatives("") == []


def test_an_alternative_the_teacher_never_said_is_reported():
    assert ungrounded_alternatives(TRANSCRIPT, "نقد / فلوس كاش") == []
    assert ungrounded_alternatives(TRANSCRIPT, "نقد / نقود كاش") == ["نقود كاش"]   # he said "فلوس"


def test_a_fix_made_of_his_words_is_applied(script):
    assert script.judge(_decision(), "نقد / نقود كاش", TRANSCRIPT) == ("apply", "every part is in the teacher's words")


def test_a_fix_with_a_word_he_never_said_is_refused(script):
    verdict, reason = script.judge(_decision(new="نقد / نقود كاش", expect_old="نقد"), "نقد", TRANSCRIPT)
    assert verdict == "skip" and "نقود كاش" in reason


def test_a_card_that_changed_since_it_was_judged_is_left_alone(script):
    verdict, reason = script.judge(_decision(), "معنى تاني خالص", TRANSCRIPT)
    assert verdict == "skip" and "changed since it was judged" in reason


def test_an_already_fixed_card_and_a_missing_card_are_skipped(script):
    assert script.judge(_decision(), "نقد / فلوس كاش", TRANSCRIPT)[0] == "skip"
    assert script.judge(_decision(), None, TRANSCRIPT) == ("skip", "the card no longer exists")


def test_without_a_transcript_nothing_is_applied(script):
    assert script.judge(_decision(), "نقد / نقود كاش", "")[0] == "skip"


def test_the_written_exception_is_the_only_way_past_the_transcript_check(script):
    d = _decision(new="استاكوزا", expect_old="x", unverified_ok="الإملاء الصحيح")
    assert script.judge(d, "x", TRANSCRIPT)[0] == "apply"
    assert script.judge(_decision(new="استاكوزا", expect_old="x"), "x", TRANSCRIPT)[0] == "skip"


# ---- meaning_check: how well his words next to the term support a card's meaning -------------------------
from flashcards.audio_audit import meaning_check  # noqa: E402

CHECK = "\n".join([
    "Counter | يعني الكاونتر أو الشباك.",
    "cash | نقد، فلوس كاش.",
    "Hang | يعلق.",
    "Now let's talk about something else entirely.",
    "ثم أكمل بالحديث عن سطح المطبخ هنا.",
])


def test_meaning_check_full_when_every_alternative_is_in_his_words_next_to_the_term():
    assert meaning_check(CHECK, "counter", "الكاونتر أو الشباك") == "full"
    assert meaning_check(CHECK, "hang", "يعلق") == "full"
    assert meaning_check(CHECK, "cash", "نقد / فلوس كاش") == "full"


def test_meaning_check_partial_when_some_alternative_was_never_said():
    assert meaning_check(CHECK, "cash", "نقد / نقود كاش") == "partial"       # he said فلوس, not نقود


def test_meaning_check_global_when_the_meaning_is_said_but_not_about_this_term():
    assert meaning_check(CHECK, "counter", "سطح المطبخ") == "global"


def test_meaning_check_none_and_absent():
    assert meaning_check(CHECK, "counter", "كلام لم يقله أحد") == "none"
    assert meaning_check(CHECK, "toolbox", "شنطة العدة") == "absent"
    assert meaning_check(CHECK, "hang", "") == "none"


def test_a_differences_term_is_judged_by_its_parts_not_as_one_phrase():
    from flashcards.audio_audit import term_status

    lines = ["express lane | يعني ممر سريع.", "aisle | يعني ممر المتجر."]
    assert term_status("lane vs. aisle", lines) == "said"                 # both sides are taught
    assert term_status("lane vs aisle", lines) == "said"
    assert term_status("faint vs. pass out", lines) == "absent"           # neither side is
    assert meaning_check("\n".join(lines), "lane vs. aisle", "ممر") != "absent"
