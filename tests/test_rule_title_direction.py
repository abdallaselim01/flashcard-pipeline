"""Rule-section titles: English-only -> one left-aligned LTR block; Arabic -> RTL as before."""
from types import SimpleNamespace

from flashcards import anki


def _sec(title):
    return SimpleNamespace(title=title, explanation="شرح", examples=["An example."])


def test_english_title_is_a_single_left_aligned_ltr_block():
    html = anki._render_rule_title("ordering past events with 'by the time'")
    assert 'dir="ltr"' in html and "text-align:left" in html
    assert "<span" not in html  # no per-run isolates that an RTL line would lay out in reverse
    assert "ordering past events with 'by the time'" in html


def test_english_title_with_markup_characters_is_escaped():
    assert "&amp;" in anki._render_rule_title("Do & Does") and "<b>" not in anki._render_rule_title("<b>x</b>")


def test_arabic_title_keeps_the_rtl_rendering_with_isolated_latin_runs():
    html = anki._render_rule_title("التعبير عن سبب (verb-ing + had been) مستمر")
    assert 'dir="ltr" style' not in html.split("</div>")[0].split(">")[0]  # the div itself is not forced LTR
    assert html.startswith('<div class="rule-section-title">')  # the div itself carries no forced direction
    # the whole formula is ONE left-to-right unit (isolating each word separately reversed it inside the Arabic)
    assert '<span dir="ltr">(verb-ing + had been)</span>' in html


def test_rendered_sections_use_the_new_title_block():
    html = anki._render_rule_sections([_sec("ordering past events")], ["vidAAAAAAAA"])
    assert 'class="rule-section-title" dir="ltr"' in html and 'data-vid="vidAAAAAAAA"' in html
