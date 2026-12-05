"""
Deterministic, Anki-free logic for the SECTIONS of a cumulative rule card.

A rule card (one per parent grammar rule) accumulates one `.rule-section` block per
sub-topic, each stamped with `data-vid` = the lesson that contributed it (see
anki._render_rule_sections). Everything that has to reason about those blocks lives
here, in one place, so the live pipeline (anki.plan_rule_updates), the cycle-review
page, the maintenance script (scripts/dedupe_rule_sections.py) and the weekly health
check can never disagree about what a section is or when two of them are the same.

Why this exists: whether a new section "restates" an existing one used to be left
entirely to the merge model's judgement (rule_merge.py), with nothing in code to stop
the SAME lesson from appending its content again when it was re-processed (a replay, a
re-run after a prompt fix) or when it produced several overlapping rule items in one
run. The same lesson then showed the same explanation and the same teacher examples
two or three times on one card. The model's judgement is still used (it sees which
sections already came from this lesson), but the guarantee now comes from code:

    two sections of the SAME lesson that share (most of) their example sentences are
    the same content.

Examples are the comparison key because they are the teacher's own sentences, so they
survive re-extraction almost verbatim (only ASR-level wording noise differs), unlike the
Arabic explanation and the title, which the model rephrases on every run. Sections of
DIFFERENT lessons are never compared: a teacher legitimately revisits a sub-topic and
the cumulative card is meant to keep both.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from typing import Iterable, Sequence

_DIV_TOKEN = re.compile(r"<div\b|</div>")
_SECTION_START = re.compile(r'<div class="rule-section"(?: data-vid="([\w-]+)")?>')
_TAG = re.compile(r"<[^>]+>")
_TITLE = re.compile(r'<div class="rule-section-title"[^>]*>(.*?)</div>', re.S)
# A rule section written in the teacher's own order has its example sentences INSIDE the body, as
# `<div class="rule-ex">` boxes between the paragraphs (see anki._render_body).
_BLOCK = re.compile(r'<p(?:\s[^>]*)?>(.*?)</p>|<div class="rule-ex"[^>]*>(.*?)</div>', re.S)
INLINE = "\u00bb"  # an example paragraph in a section's explanation text starts with this
_LI = re.compile(r"<li>(.*?)</li>", re.S)
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

# A sentence matches another in three cases (see sentences_match): they have the same words; the
# shorter one is a complete FRAGMENT of the longer ("After entering his password" is the start of
# "After entering his password, he scrolled ..." -- the same example, cut differently by two runs);
# or both are long and nearly the same, this share of the shorter one's words appearing in the longer
# (containment, not Jaccard: "...had been running." ~ "...had been running and playing football...").
SENTENCE_MATCH = 0.8
# Two sections are the same content when this share of the SMALLER example list matches.
SECTION_MATCH = 0.5
# A fragment needs at least this many distinct words to count as "part of" another sentence.
_MIN_FRAGMENT = 3
# The one-word tolerance is ONLY for sentences with at least this many distinct words. In a short
# sentence one word is the whole point ("Ahmed has gone to London" vs "Ahmed has been to London" is
# the been/gone contrast the lesson teaches, not wording noise), whereas in a long one it is
# ASR/model noise ("started talking" vs "started speaking Spanish").
_EXACT_BELOW = 7

# Contractions are expanded so "I've eaten sushi" and "I have eaten sushi" are the same sentence.
_CONTRACTIONS = [
    (re.compile(r"n't\b"), " not"), (re.compile(r"'ve\b"), " have"), (re.compile(r"'ll\b"), " will"),
    (re.compile(r"'re\b"), " are"), (re.compile(r"'m\b"), " am"), (re.compile(r"'d\b"), " would"),
    (re.compile(r"'s\b"), ""),
]


# ------------------------------------------------------------------ splitting / parsing

def split_section_spans(back_html: str) -> list[tuple[str | None, int, int]]:
    """(video id or None, start, end) of every top-level `.rule-section` in a rule card's
    Back. Sections are nested <div>s, so the end is found by counting div depth, not with a
    non-greedy regex."""
    out: list[tuple[str | None, int, int]] = []
    for m in _SECTION_START.finditer(back_html):
        depth, end = 0, None
        for tok in _DIV_TOKEN.finditer(back_html, m.start()):
            depth += -1 if tok.group(0) == "</div>" else 1
            if depth == 0:
                end = tok.end()
                break
        if end is not None:
            out.append((m.group(1) or None, m.start(), end))
    return out


def split_sections(back_html: str) -> list[tuple[str | None, str]]:
    """(video id or None, section_html) for each section, in order."""
    return [(vid, back_html[s:e]) for vid, s, e in split_section_spans(back_html)]


def _text(fragment: str) -> str:
    return _html.unescape(_TAG.sub("", fragment)).strip()


@dataclass(frozen=True)
class SectionRef:
    """A section reduced to what comparison and prompting need."""
    vid: str | None
    title: str
    explanation: str
    examples: tuple[str, ...]


def parse_section_html(vid: str | None, section_html: str) -> SectionRef:
    m = _TITLE.search(section_html)
    title = _text(m.group(1)) if m else ""
    paragraphs, inline = [], []
    for pm in _BLOCK.finditer(section_html):
        if pm.group(1) is not None:
            t = _text(pm.group(1))
            if t:
                paragraphs.append(t)
        else:
            t = _text(pm.group(2))
            if t:
                paragraphs.append(f"{INLINE} {t}")
                inline.append(t)
    examples = tuple(t for t in (_text(li) for li in _LI.findall(section_html)) if t) + tuple(inline)
    return SectionRef(vid, title, "\n\n".join(paragraphs), examples)


def is_example_paragraph(p: str) -> bool:
    """An example sentence of the teacher's is marked with INLINE when the card is built (the extraction model says which
    paragraphs are examples). Code never guesses it from the script: his English definitions are English too."""
    p = p.strip()
    return p.startswith(INLINE)


def inline_examples(explanation: str) -> tuple[str, ...]:
    """The teacher's own English sentences written inside an explanation text, in order."""
    return tuple(p.strip()[len(INLINE):].strip() if p.strip().startswith(INLINE) else p.strip()
                 for p in explanation.split("\n\n") if p.strip() and is_example_paragraph(p))


def parse_sections(back_html: str) -> list[SectionRef]:
    return [parse_section_html(vid, html) for vid, html in split_sections(back_html)]


def refs_from_sections(sections, vids: Sequence[str | None]) -> list[SectionRef]:
    """SectionRefs for rule_merge.RuleSection objects (title/explanation/examples) with their
    lesson ids, so a card updated earlier in the same batch is described like a stored one."""
    return [
        SectionRef(vids[i] if i < len(vids) else None, s.title, s.explanation, tuple(s.examples) or inline_examples(s.explanation))
        for i, s in enumerate(sections)
    ]


# ------------------------------------------------------------------ similarity

def _words(sentence: str) -> frozenset[str]:
    text = _html.unescape(sentence).lower().replace("\u2019", "'")
    for rx, repl in _CONTRACTIONS:
        text = rx.sub(repl, text)
    return frozenset(_WORD.findall(text))


def sentences_match(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:  # no Latin words (e.g. an Arabic-only line): only an identical line counts
        return bool(a.strip()) and a.strip().lower() == b.strip().lower()
    if wa == wb:
        return True
    small, large = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if len(small) >= _MIN_FRAGMENT and small <= large:
        return True  # the shorter is a complete fragment of the longer
    if len(small) >= _EXACT_BELOW:
        return len(wa & wb) / len(small) >= SENTENCE_MATCH
    return False


def examples_overlap(a: Sequence[str], b: Sequence[str], threshold: float = SECTION_MATCH) -> bool:
    """True when at least `threshold` of the smaller example list has a matching sentence in
    the other. Lists with no examples are never judged equal (nothing to compare)."""
    if not a or not b:
        return False
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    hits = sum(1 for x in small if any(sentences_match(x, y) for y in large))
    return hits / len(small) >= threshold


def is_replay(new_examples: Sequence[str], same_lesson_example_lists: Iterable[Sequence[str]]) -> bool:
    """True when content with `new_examples` is already recorded by a section the SAME lesson
    contributed (the caller passes only that lesson's sections)."""
    return any(examples_overlap(new_examples, existing) for existing in same_lesson_example_lists)


def duplicate_clusters(refs: Sequence[SectionRef]) -> list[list[int]]:
    """Groups of section indexes (size >= 2) that are the same content: same lesson id and
    overlapping examples, transitively. Sections with no lesson id are never grouped, since
    there is no way to tell whether they came from one lesson."""
    parent = list(range(len(refs)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(refs)):
        for j in range(i + 1, len(refs)):
            if refs[i].vid and refs[i].vid == refs[j].vid and examples_overlap(refs[i].examples, refs[j].examples):
                parent[find(j)] = find(i)
    groups: dict[int, list[int]] = {}
    for i in range(len(refs)):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def shares_an_example(a: Sequence[str], b: Sequence[str]) -> bool:
    """True when the two lists have at least one sentence in common (informational use only:
    one shared sentence is a hint of one sub-topic, not proof)."""
    return any(sentences_match(x, y) for x in a for y in b)


def title_similar(a: str, b: str, threshold: float = 0.75) -> bool:
    """Informational only (never used to drop anything): titles whose words largely coincide."""
    wa, wb = _words(a), _words(b)
    n = min(len(wa), len(wb))
    return n >= 2 and len(wa & wb) / n >= threshold


# ------------------------------------------------------------------ what the merge model sees

def describe_for_merge(refs: Sequence[SectionRef], current_vid: str | None) -> str:
    """Plain-text rendering of a card's sections for the merge prompt, each labelled with
    where it came from, so the model can see that a section was already contributed by the
    lesson it is merging right now (= a re-run) instead of guessing from flattened text."""
    blocks = []
    for i, s in enumerate(refs, 1):
        if current_vid and s.vid == current_vid:
            source = "THIS lesson"
        elif s.vid:
            source = "earlier lesson"
        else:
            source = "unknown lesson"
        block = f"Section {i} [{source}]: {s.title}\n{s.explanation}".rstrip()
        if s.examples:
            block += "\nExamples:\n" + "\n".join(f"- {e}" for e in s.examples)
        blocks.append(block)
    return "\n\n".join(blocks)
