import types
"""Gloss selection (meaning_repair.py): the model lists and classifies the teacher's statements, code ranks and
verifies them; plus the self-healing of unverifiable meanings and the clitic-tolerant excerpt match."""
from types import SimpleNamespace

import pytest

from flashcards import meaning_repair as mr
from flashcards.extractor import VocabItem
from flashcards.grounding import contains_phrase, ground_items, normalize

TRANSCRIPT = "ثم قال الطيار للركاب اهلا بكم وبعد ذلك جاء الكابتن الى المقصورة"
COURSE = SimpleNamespace(ground_meanings=True, system_prompt="rules", id="t", gemini_models=["m"])


def test_excerpt_differing_only_by_a_clitic_prefix_is_found():
    hay = normalize(TRANSCRIPT)
    assert contains_phrase(hay, normalize("طيار"))          # transcript has "الطيار"
    assert contains_phrase(hay, normalize("الكابتن"))
    assert not contains_phrase(hay, normalize("سائق"))        # a different word still fails


def test_meaning_supported_survives_real_caption_noise():
    from flashcards.grounding import meaning_supported
    words = normalize("يعني ان تجعل الجمهور يصفق ق بحراره ابد او يضحك بشده والرهن العقاري هو وانك تصعد علي متن الطايره").split()
    assert meaning_supported(words, "أن تجعل الجمهور يصفق بحرارة أو يضحك بشدة")   # ASR noise words inside the phrase
    assert meaning_supported(words, "رهن عقاري")                                  # article on every word
    assert meaning_supported(words, "يصعد على متن الطائرة")                       # teacher says it to "you" (تصعد)
    assert not meaning_supported(words, "كلام مخترع تماما ما قاله المعلم ابدا")   # never said


def _item(term, meaning, source):
    return VocabItem(term=term, meaning=meaning, meaning_source=source, category="vocabulary")


def _st(source, meaning="", role="teaching", flagged=False, normalized=False, literal=False):
    return mr.Statement(source=source, meaning=meaning, role=role, flagged=flagged,
                        normalized=normalized, literal=literal)


def _ans(**by_term):
    return mr.RepairResult(entries=[mr.RepairEntry(term=t, statements=list(sts)) for t, sts in by_term.items()])


def _setup(monkeypatch, answers, tmp_path=None):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(mr, "make_client", lambda: object())
    if tmp_path is not None:
        monkeypatch.setattr(mr, "SKIPPED_DIR", tmp_path)
    seq = list(answers) if isinstance(answers, list) else None
    monkeypatch.setattr(mr, "_call", lambda *a, **k: (seq.pop(0) if seq else None) if seq is not None else answers)


def _run(items, transcript=TRANSCRIPT, **kw):
    return mr.repair_and_filter(COURSE, items, transcript, log=lambda m: None, **kw)


# --- the self-healing repair (default mode) -----------------------------------------------------------
def test_unverifiable_terms_are_repaired_or_not_created(monkeypatch, tmp_path):
    items = [_item("pilot", "سائق الطائرة", "سائق الطائرة"),  # meaning not in the transcript -> repairable
             _item("trowel", "فأس صغير", "فأس صغير")]          # never taught -> must not become a card
    ground_items(items, TRANSCRIPT)
    assert [i.meaning_status for i in items] == ["unverified", "unverified"]
    _setup(monkeypatch, _ans(pilot=[_st("الطيار", "طيار")], trowel=[]), tmp_path)
    assert _run(items, video_id="vid1") == ["trowel"]
    assert [i.term for i in items] == ["pilot"] and items[0].meaning_status == "verified"
    assert (tmp_path / "vid1.json").exists()


def test_model_outage_never_drops_cards_by_default(monkeypatch, tmp_path):
    items = [_item("trowel", "فأس صغير", "فأس صغير")]
    ground_items(items, TRANSCRIPT)
    _setup(monkeypatch, None, tmp_path)                        # every model failed
    assert _run(items) == []
    assert len(items) == 1                                     # kept (tagged), nothing silently lost


def test_strict_mode_raises_on_an_outage_so_the_outer_retry_can_wait(monkeypatch, tmp_path):
    items = [_item("pilot", "طيار", "الطيار")]
    ground_items(items, TRANSCRIPT)
    _setup(monkeypatch, None, tmp_path)
    with pytest.raises(RuntimeError):
        _run(items, select_all=True, strict=True)
    assert len(items) == 1


def test_a_made_up_source_is_rejected(monkeypatch, tmp_path):
    items = [_item("pilot", "سائق الطائرة", "ليس موجودا")]
    ground_items(items, TRANSCRIPT)
    _setup(monkeypatch, _ans(pilot=[_st("كلام مخترع", "طيار")]), tmp_path)
    assert _run(items) == ["pilot"]


# --- 'reworded' (a real excerpt, but words the teacher did not say) gets its repair
BAD = "\u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0627\u0644\u062e\u0627\u0631\u062c"
GOOD = "\u064a\u0637\u0631\u062f \u0623\u0648 \u064a\u0631\u0645\u064a \u0628\u0631\u0629"
THROW_TRANSCRIPT = "\u0641\u0639\u0644 \u0645\u0631\u0643\u0628 throw out \u064a\u0639\u0646\u064a " + GOOD
SPILL_T = "\u0633\u0643\u0628 \u0627\u0644\u0642\u0647\u0648\u0647"
SPILL = "\u064a\u0633\u0643\u0628"


def test_reworded_meaning_is_repaired_to_the_teachers_words(monkeypatch, tmp_path):
    items = [_item("throw out", BAD, GOOD)]
    ground_items(items, THROW_TRANSCRIPT)
    assert items[0].meaning_status == "reworded"
    _setup(monkeypatch, _ans(**{"throw out": [_st(GOOD)]}), tmp_path)
    assert _run(items, THROW_TRANSCRIPT) == []
    assert items[0].meaning == GOOD and items[0].meaning_status == "verified"


def test_what_the_model_wrote_is_ignored_the_card_gets_his_own_words(monkeypatch, tmp_path):
    items = [_item("throw out", BAD, GOOD)]
    ground_items(items, THROW_TRANSCRIPT)
    _setup(monkeypatch, _ans(**{"throw out": [_st(GOOD, BAD)]}), tmp_path)    # the model wrote words he never said
    assert _run(items, THROW_TRANSCRIPT) == []
    assert items[0].meaning == GOOD and items[0].meaning_status == "verified"


def test_a_declared_change_of_form_keeps_the_models_text(monkeypatch, tmp_path):
    items = [_item("spill", SPILL, "كلام مش موجود")]  # not an excerpt -> unverified
    ground_items(items, SPILL_T)
    assert items[0].meaning_status == "unverified"
    _setup(monkeypatch, _ans(spill=[_st("سكب", SPILL, normalized=True)]), tmp_path)
    assert _run(items, SPILL_T) == []
    assert items[0].meaning == SPILL and items[0].meaning_status == "verified"


def test_an_undeclared_change_of_form_never_reaches_the_card(monkeypatch, tmp_path):
    items = [_item("spill", SPILL, "كلام مش موجود")]
    ground_items(items, SPILL_T)
    _setup(monkeypatch, _ans(spill=[_st("سكب", SPILL)]), tmp_path)       # not flagged normalized
    assert _run(items, SPILL_T) == []
    assert items[0].meaning == "سكب" and items[0].meaning_status == "verified"   # his word, copied


def test_the_models_formal_word_for_his_colloquial_one_never_reaches_the_card(monkeypatch, tmp_path):
    t = "Garden الحديقة بتاعة البيت الكبير وبعدين كلام"
    it = _item("garden", "حديقة", "حديقة")
    ground_items([it], t)
    _setup(monkeypatch, _ans(garden=[_st("الحديقة بتاعة البيت الكبير", "الحديقة بتاعة البيت الصغير")]), tmp_path)
    _run([it], t, select_all=True)
    assert it.meaning == "الحديقة بتاعة البيت الكبير"


def test_a_normalized_claim_cannot_rescue_an_empty_statement(monkeypatch, tmp_path):
    items = [_item("trowel", "\u0641\u0623\u0633 \u0635\u063a\u064a\u0631", "\u0641\u0623\u0633 \u0635\u063a\u064a\u0631")]
    ground_items(items, TRANSCRIPT)
    _setup(monkeypatch, _ans(trowel=[_st("", "", normalized=True)]), tmp_path)
    assert _run(items) == ["trowel"]                                          # still not created


def test_round_two_tells_the_model_what_was_wrong(monkeypatch, tmp_path):
    items = [_item("pilot", "سائق الطائرة", "سائق الطائرة")]
    ground_items(items, TRANSCRIPT)
    seen, answers = [], [_ans(pilot=[_st("كلام مخترع", "طيار")]), _ans(pilot=[_st("الطيار", "طيار")])]
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(mr, "make_client", lambda: object())
    monkeypatch.setattr(mr, "SKIPPED_DIR", tmp_path)
    monkeypatch.setattr(mr, "_call", lambda client, models, sp, contents, log: seen.append(contents) or answers.pop(0))
    assert _run(items) == []
    assert "not a consecutive excerpt" not in seen[0] and "not a consecutive excerpt" in seen[1]
    assert items[0].meaning_status == "verified"


def test_verify_items_is_the_single_stage_ground_then_select_then_drop(monkeypatch, tmp_path):
    from flashcards.extractor import verify_items
    kept = _item("throw out", BAD, GOOD)       # real excerpt, a different word -> selected from his words
    lost = _item("trowel", "\u0641\u0623\u0633 \u0635\u063a\u064a\u0631", "\u0641\u0623\u0633 \u0635\u063a\u064a\u0631")  # no excerpt anywhere
    items = [kept, lost]
    _setup(monkeypatch, _ans(**{"throw out": [_st(GOOD)], "trowel": []}), tmp_path)
    assert verify_items(COURSE, items, THROW_TRANSCRIPT, log=lambda m: None) == ["trowel"]
    assert [it.term for it in items] == ["throw out"] and items[0].meaning == GOOD and items[0].meaning_status == "verified"


# --- the selection rule itself: flagged > teaching > translation, then the earliest; all checked by code
LATE_T = ("we're late يعني إحنا اتأخرنا خلاص the conductor will throw us out "
            "she says we're late فاتنا الميعاد ودي كلمه جديده اكتبها عندك")
TRANSLATION = "إحنا اتأخرنا خلاص"
TEACHING = "فاتنا الميعاد"


def _late():
    # the extraction picked the running translation: authentic ('verified'), but not the one he teaches
    it = _item("We're late", "إحنا اتأخرنا", "إحنا اتأخرنا")
    ground_items([it], LATE_T)
    assert it.meaning_status == "verified"
    return it


def test_the_teaching_statement_beats_the_sentence_translation(monkeypatch, tmp_path):
    it = _late()
    _setup(monkeypatch, _ans(**{"We're late": [_st(TRANSLATION, role="translation"),
                                                 _st(TEACHING, "فاتنا الميعاد")]}), tmp_path)
    assert _run([it], LATE_T, select_all=True) == []
    assert it.meaning == TEACHING and it.meaning_status == "verified"      # copied from the transcript


def test_the_choice_does_not_depend_on_the_order_the_model_lists_them(monkeypatch, tmp_path):
    it = _late()
    _setup(monkeypatch, _ans(**{"We're late": [_st(TEACHING, "فاتنا الميعاد"),
                                                 _st(TRANSLATION, role="translation")]}), tmp_path)
    _run([it], LATE_T, select_all=True)
    assert it.meaning == TEACHING


def test_flagged_beats_a_plain_teaching_statement(monkeypatch, tmp_path):
    t = "الاول بدري ثم التاني متاخر اكتبها"
    it = _item("w", "الاول بدري", "الاول بدري")
    ground_items([it], t)
    _setup(monkeypatch, _ans(w=[_st("الاول بدري"), _st("التاني متاخر", flagged=True)]), tmp_path)
    _run([it], t, select_all=True)
    assert it.meaning == "التاني متاخر"


def test_within_a_rank_the_earliest_in_the_transcript_wins(monkeypatch, tmp_path):
    t = "الاول بدري ثم التاني متاخر"
    it = _item("w", "التاني متاخر", "التاني متاخر")
    ground_items([it], t)
    _setup(monkeypatch, _ans(w=[_st("التاني متاخر"), _st("الاول بدري")]), tmp_path)   # listed late-first
    _run([it], t, select_all=True)
    assert it.meaning == "الاول بدري"


def test_a_translation_is_used_when_it_is_the_only_statement(monkeypatch, tmp_path):
    it = _item("We're late", "فاتنا", "فاتنا الميعاد")
    ground_items([it], LATE_T)
    _setup(monkeypatch, _ans(**{"We're late": [_st(TRANSLATION, role="translation")]}), tmp_path)
    _run([it], LATE_T, select_all=True)
    assert it.meaning == TRANSLATION and it.meaning_status == "verified"


def test_an_invented_statement_never_wins_even_when_flagged_and_listed_first(monkeypatch, tmp_path):
    it = _late()
    _setup(monkeypatch, _ans(**{"We're late": [_st("كلام مخترع تماما", flagged=True),
                                                 _st(TRANSLATION, role="translation")]}), tmp_path)
    _run([it], LATE_T, select_all=True)
    assert it.meaning == TRANSLATION


def test_the_card_gets_his_literal_words_whatever_the_model_wrote(monkeypatch, tmp_path):
    t = "general cooking كلمات بقى عن الطبخ بشكل عام"
    it = _item("General cooking", "الطبخ بشكل عام", "الطبخ بشكل عام")
    ground_items([it], t)
    _setup(monkeypatch, _ans(**{"General cooking": [_st("كلمات بقى عن الطبخ بشكل عام", "الطبخ بشكل عام")]}), tmp_path)
    assert _run([it], t, select_all=True) == []
    assert it.meaning == "كلمات بقى عن الطبخ بشكل عام" and it.meaning_status == "verified"   # nothing dropped


def test_select_all_keeps_a_verified_gloss_when_the_model_returns_nothing_usable(monkeypatch, tmp_path):
    it = _item("pilot", "طيار", "الطيار")
    ground_items([it], TRANSCRIPT)
    _setup(monkeypatch, _ans(pilot=[]), tmp_path)
    assert _run([it], select_all=True) == []
    assert [i.term for i in [it]] == ["pilot"] and it.meaning == "طيار" and it.meaning_status == "verified"


def test_select_all_covers_vocabulary_only(monkeypatch, tmp_path):
    seen = []
    voc, diff = _item("pilot", "طيار", "الطيار"), VocabItem(term="a vs. b", meaning="الفرق", category="differences")
    ground_items([voc], TRANSCRIPT)
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setattr(mr, "make_client", lambda: object())
    monkeypatch.setattr(mr, "SKIPPED_DIR", tmp_path)
    monkeypatch.setattr(mr, "_call", lambda client, models, sp, contents, log: seen.append(contents) or _ans(pilot=[_st("الطيار", "طيار")]))
    _run([voc, diff], select_all=True)
    assert len(seen) == 1 and "pilot" in seen[0] and "a vs. b" not in seen[0]


def test_the_figurative_sense_of_an_idiom_beats_its_literal_one_even_when_the_literal_is_earlier(monkeypatch, tmp_path):
    t = "الراكب اللي بيقعد ورا ينصح السواق ثم اي شخص بيحاول يتحكم في كل حاجه"
    it = _item("backseat driver", "الراكب اللي بيقعد ورا", "الراكب اللي بيقعد ورا")
    ground_items([it], t)
    _setup(monkeypatch, _ans(**{"backseat driver": [_st("الراكب اللي بيقعد ورا ينصح السواق", literal=True),
                                                    _st("اي شخص بيحاول يتحكم في كل حاجه")]}), tmp_path)
    _run([it], t, select_all=True)
    assert it.meaning == "اي شخص بيحاول يتحكم في كل حاجه"


def test_the_gloss_task_defines_the_meaning_boundaries_and_the_classification_flags():
    task = mr.GLOSS_TASK
    # `source` is ONLY the meaning (judged in context); what else he says about the term goes to `extra`
    assert "ONLY the meaning" in task and "never the whole translated sentence" in task
    assert "`extra`" in task and "it must never repeat the words of `source`" in task
    assert "`literal`" in task and "`flagged`" in task and "`normalized`" in task and "اكتبها عندك" in task
    assert "never put a formal word in place of his colloquial one" in task


def test_his_extra_words_become_the_cards_only_note_and_the_meaning_stays_clean():
    hay_text = "كلمة bakery يعني مخبز جاية من bake يعني يخبز"
    it = types.SimpleNamespace(term="bakery", meaning="x", meaning_source="x", notes="AI paraphrase of the origin",
                               meaning_status="", category="vocabulary", example="", teacher_examples=[])
    st = mr.Statement(source="مخبز", extra="جاية من bake يعني يخبز", role="teaching")
    assert mr._problem(st, mr.normalize(hay_text)) == ""
    mr.apply_statement(it, st, hay_text)
    assert it.meaning == "مخبز" and it.notes == "جاية من bake يعني يخبز"


def test_no_extra_means_no_note_so_the_models_own_note_never_duplicates_the_meaning():
    hay_text = "كلمة hurry يعني يسرع"
    it = types.SimpleNamespace(term="hurry", meaning="x", meaning_source="x", notes="يسرع (بصيغة تانية)",
                               meaning_status="", category="vocabulary", example="", teacher_examples=[])
    mr.apply_statement(it, mr.Statement(source="يسرع", role="teaching"), hay_text)
    assert it.meaning == "يسرع" and it.notes == ""


def test_an_extra_that_is_not_in_the_transcript_is_rejected():
    st = mr.Statement(source="مخبز", extra="جملة ما قالهاش المعلم", role="teaching")
    assert "extra" in mr._problem(st, mr.normalize("كلمة bakery يعني مخبز"))


def test_cards_follow_the_order_the_lesson_teaches_them():
    hay_text = "اول كلمة cashier يعني كاشير بعدين بقى كلمة basket يعني سلة وفي الاخر حاجة checkout مكان الدفع"
    mk = lambda term, src: types.SimpleNamespace(term=term, meaning_source=src)
    items = [mk("basket", "سلة"), mk("cashier", "كاشير"), mk("checkout", "مكان الدفع"), mk("no source", "")]
    # the second pass appended `checkout` last, as in the real run; the teacher's order is cashier, basket, checkout
    mr.order_by_transcript(items, hay_text)
    assert [i.term for i in items] == ["cashier", "basket", "checkout", "no source"]
