"""
Tests for anki.py's _format_back() -- the single source of truth for a
card's Back-field HTML, shared by the live pipeline AND
cardedit.py (used by scripts/audit_cards.py: it deliberately
re-renders via the real _format_back rather than a separate template, so
corrected cards are indistinguishable from freshly-generated ones).

These tests exist mainly to catch a regression in the "differences" card
path specifically -- that's the path that was buggy before (duplicated
content) and the one the migration script depends on matching exactly.

Note: _isolate_ltr_runs (see anki.py) wraps individual English word-runs
in their own <span dir="ltr">...</span> for correct RTL rendering -- this
is intentional, existing behavior, not something these tests should fight.
So assertions here check that the distinguishing WORDS are present, not
that a long English phrase survives as one unbroken substring.
"""
from __future__ import annotations

from flashcards.anki import _format_back
from flashcards.extractor import VocabItem, ComparePart


def test_format_back_plain_vocab_item():
    item = VocabItem(term="delighted", meaning="very happy", example="I was delighted.", category="vocab")
    html = _format_back(item)
    assert "vocab-meaning" in html
    assert "very happy" in html
    assert "I was delighted." in html
    assert "vocab-example" in html


def test_format_back_plain_vocab_item_without_notes_omits_notes_block():
    item = VocabItem(term="delighted", meaning="very happy", category="vocab")
    html = _format_back(item)
    assert "vocab-note" not in html


def test_format_back_with_notes_includes_notes_block():
    item = VocabItem(term="delighted", meaning="very happy", notes="a stronger word than happy", category="vocab")
    html = _format_back(item)
    assert "vocab-note" in html
    assert "stronger" in html and "word" in html and "than" in html and "happy" in html


def test_format_back_differences_card_renders_each_compare_part_once():
    item = VocabItem(
        term="bake vs. roast",
        meaning="",
        category="differences",
        compare=[
            ComparePart(term="bake", definition="the method for liquid batter foods that set in the oven"),
            ComparePart(term="roast", definition="the method for solid meat foods that brown while cooking"),
        ],
    )
    html = _format_back(item)

    # Each term must appear -- and, critically, appear only ONCE: the
    # original bug this schema fixed was the same distinction ("bake" vs
    # "roast") being said twice, in two different registers.
    assert html.count("bake") == 1
    assert html.count("roast") == 1
    assert "liquid" in html and "batter" in html and "oven" in html
    assert "solid" in html and "meat" in html and "brown" in html
    assert "vocab-compare-row" in html
    assert html.count("vocab-compare-row") == 2  # one row per ComparePart, no duplication


def test_format_back_differences_card_with_leftover_notes():
    item = VocabItem(
        term="on time vs. in time",
        meaning="",
        notes="a rare edge-case tip that did not belong to either term",
        category="differences",
        compare=[
            ComparePart(term="on time", definition="at the exact scheduled moment"),
            ComparePart(term="in time", definition="before the deadline with room to spare"),
        ],
    )
    html = _format_back(item)
    assert html.count("vocab-compare-row") == 2
    assert "edge-case" in html and "did not belong" in html
