"""
Read an EXISTING vocabulary/differences note back into a VocabItem and re-render it with
anki._format_back, so a stored card can be corrected through the same code path that creates
new cards (one renderer, no hand-edited HTML).

Used by scripts/audit_cards.py. `parse_back` is the inverse of `anki._format_back`;
`roundtrip_ok` proves, per card, that parsing then re-rendering reproduces the stored HTML
byte for byte -- the script refuses to touch a card for which that does not hold.
"""
from __future__ import annotations

import re

from .anki import _format_back
from .extractor import ComparePart, TeacherExample, VocabItem

_TAG = re.compile(r"<[^>]+>")
_ROW = re.compile(r'<div class="vocab-compare-row">(.*?)</div>', re.S)
_ROW_TERM_DEF = re.compile(
    r'<span class="vocab-compare-term">(.*?)</span><span class="vocab-compare-def">(.*)</span>$', re.S
)
_MEANING = re.compile(r'<div class="vocab-meaning">(.*?)</div>', re.S)
_EXAMPLE = re.compile(r'<div class="vocab-example">(.*?)</div>', re.S)
_NOTE = re.compile(r'<div class="vocab-note">(.*?)</div>', re.S)
_AUDIO = re.compile(r'\s*<audio controls src="([^"]+)"[^>]*></audio>')
_GLOSS_DEF = re.compile(r"^<b>(.*?)</b>(?: \u2014 (.*))?$", re.S)


# A differences card exists in two layouts, both written by anki._format_back:
#   * rows  -- one vocab-compare-row per word whose definition cell starts with the word's bold Arabic gloss (<b>gloss</b> -- ...);
#   * block -- the teacher's own paragraphs per word (anki._compare_blocks_html): the definition cell holds <p>/rule-ex elements and
#     there is deliberately no separate gloss, because his explanation is the meaning.
# Everything that has to tell them apart (the health check, the audit) asks these two functions, so a layout change is made here once.
_BLOCK_DEF = re.compile(r'<span class="vocab-compare-def"><(?:p[ >]|div class="rule-ex)')


def is_block_compare(back_html: str) -> bool:
    """True for a differences card in the block layout. parse_back cannot read it back losslessly (it flattens the paragraphs), so it is
    never row-edited or audited -- it is written by the extraction, in the teacher's words."""
    return bool(_BLOCK_DEF.search(back_html))


def compare_rows_without_gloss(back_html: str) -> int:
    """How many rows of a differences card in the rows layout lack the bold Arabic gloss. A block-layout card (and a differences card
    written as one body) has no gloss rows by design, so it always returns 0."""
    if "vocab-body" in back_html or is_block_compare(back_html):
        return 0
    rows = back_html.count("vocab-compare-row")
    return max(rows - back_html.count("<b>"), 0) if rows else 0


def _text(html: str) -> str:
    return _TAG.sub("", html).strip()


def parse_back(back_html: str, term: str, category: str) -> tuple[VocabItem, str, list[str]]:
    """Returns (item, example_sound_tag, teacher_example_tags)."""
    compare: list[ComparePart] = []
    for row in _ROW.findall(back_html):
        m = _ROW_TERM_DEF.match(row)
        if not m:
            continue
        term_html, def_html = m.group(1), m.group(2)
        gloss, definition = "", def_html
        g = _GLOSS_DEF.match(def_html)
        if g:
            gloss, definition = _text(g.group(1)), g.group(2) or ""
        compare.append(ComparePart(term=_text(term_html), gloss=gloss, definition=_text(definition)))

    mm = _MEANING.search(back_html)
    meaning = _text(mm.group(1)) if mm else ""

    examples: list[tuple[str, str]] = []
    for raw in _EXAMPLE.findall(back_html):
        a = _AUDIO.search(raw)
        text = _AUDIO.sub("", raw).strip()
        examples.append((text, f"[sound:{a.group(1)}]" if a else ""))

    nm = _NOTE.search(back_html)
    notes = _text(nm.group(1)) if nm else ""

    item = VocabItem(
        term=term,
        meaning=meaning,
        example=examples[0][0] if examples else "",
        notes=notes,
        category=category,
        compare=compare,
        teacher_examples=[TeacherExample(sentence=t) for t, _ in examples[1:]],
    )
    example_tag = examples[0][1] if examples else ""
    teacher_tags = [tag for _, tag in examples[1:]]
    return item, example_tag, teacher_tags


def render(item: VocabItem, example_tag: str, teacher_tags: list[str]) -> str:
    return _format_back(item, example_tag, teacher_tags)


def roundtrip_ok(back_html: str, term: str, category: str) -> bool:
    item, ex_tag, t_tags = parse_back(back_html, term, category)
    return render(item, ex_tag, t_tags) == back_html
