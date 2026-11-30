from flashcards.grounding import orthography_only, inflection_ok, term_respelling_only


def test_orthography_only_true_orthographic_variants():
    assert orthography_only("مقهي", "مقهى")
    assert orthography_only("مدرسه", "مدرسة")
    assert orthography_only("اكثر", "أكثر")


def test_scope_guard_allows_any_same_word_count_letter_level_edit():
    # The word-level linguistic call (is this a spelling fix, a verb-form fix, a confusable
    # letter, or a genuinely different word?) is intentionally left to the model -- see
    # grounding.py's module docstring. Code only checks the edit's SHAPE, not its content.
    assert orthography_only("سكب", "يسكب")          # verb tense
    assert orthography_only("تلاجة", "ثلاجة")        # sound-alike letter
    assert orthography_only("الحساب", "حساب")        # definite article
    assert orthography_only("قصير", "كبير")          # same shape -- code does NOT judge this;
    # trusting the model here is the deliberate tradeoff this module's docstring explains.


def test_scope_guard_rejects_word_count_or_disproportionate_growth():
    assert not orthography_only("موظف الاستعلامات", "موظف الاستقبال (يساعد الضيوف)")  # word count grew
    assert not orthography_only("مقهى", "")  # emptied
    assert not orthography_only("جيد", "جيد جدا وممتاز في كل شيء تقريبا وله فوائد عديدة")  # padded


def test_inflection_ok_is_the_same_shape_check():
    assert inflection_ok("سكب", "يسكب") == orthography_only("سكب", "يسكب")


def test_term_respelling_only_spacing_and_hyphens():
    assert term_respelling_only("mark down", "markdown")
    assert term_respelling_only("check in", "check-in")
    assert not term_respelling_only("mark down", "discount")