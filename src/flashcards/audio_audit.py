"""
Deterministic evidence checks against what the teacher actually SAID, as written in the lesson's audio
transcript (the single source of truth for his words). No model is involved: each function compares a card
with the transcript, so it can be re-run, tested and trusted.

These are GUARDS for the card-editing scripts (apply_card_actions / apply_meaning_fixes) and the snapshot
comparison -- they check evidence for a decision, they do not make linguistic judgments. Judging whether a
meaning is the teacher's own words is the model's job (meaning_repair, one stage of the pipeline, also run over
the whole deck with scripts/repair_existing_unverified.py --all); the Arabic heuristics that used to approximate
that judgment here were removed.

  term_status        is the card's English term something he said? (exact string work on English)
  meaning_check      is the card's Arabic meaning supported by what he said next to the term? It is
                     deliberately PERMISSIVE: it may only ever BLOCK a destructive action (a card whose meaning
                     is plausibly supported is never removed), never approve a meaning.
  taught_elsewhere   is a term not said in its own lesson taught in another one? (a mis-tagged card)
"""
from __future__ import annotations

import re

from .grounding import meaning_supported, normalize
from .languages import OR_WORD
from .termkey import sentence_contains_term

_SOUND = re.compile(r"\[sound:[^\]]*\]")
_TAG = re.compile(r"<[^>]+>")
def _clean(html: str) -> str:
    return _SOUND.sub("", _TAG.sub(" ", html)).strip()


_ALTERNATIVE_SPLIT = re.compile(r"\s+" + re.escape(OR_WORD) + r"\s+|\s*/\s*|[\u060c,]\s*")


def meaning_alternatives(meaning: str) -> list[str]:
    parts = [p.strip(" .()") for p in _ALTERNATIVE_SPLIT.split(meaning or "") if p.strip(" .()")]
    return parts or ([meaning.strip()] if (meaning or "").strip() else [])


def ungrounded_alternatives(transcript: str, meaning: str) -> list[str]:
    """The alternatives of `meaning` that occur nowhere in the lesson's transcript, i.e. renderings the
    teacher never said (a word the model added). Empty: every alternative is in his words."""
    words = normalize(transcript).split()
    return [a for a in meaning_alternatives(meaning) if not meaning_supported(words, a)]


def meaning_check(transcript: str, term: str, meaning: str, span: int = 3) -> str:
    """How well the teacher's words, where he says `term`, support the card's `meaning`:
      "full"    every alternative of the meaning is in his words next to the term (the term's line and the
                `span` lines after it -- that is where he gives the Arabic);
      "partial" some alternatives are, the rest are renderings he never said (a word the model added);
      "global"  none next to the term, but the meaning is said somewhere else in the lesson;
      "none"    the meaning is nowhere in the lesson;
      "absent"  the term itself is never said.
    A heuristic that flags cards for a human to judge: tense (سكب / يسكب), number and the definite article
    make it miss, so "none"/"partial" are candidates, not verdicts."""
    lines = [ln for ln in (transcript or "").splitlines() if ln.strip()]
    if term_status(term, lines) == "absent":
        return "absent"
    alts = meaning_alternatives(meaning)
    if not alts:
        return "none"
    first = re.split(r"\s+/\s+|\s+vs\.?\s+", term, flags=re.I)[0]
    windows = [normalize(" ".join(lines[i:i + span + 1])).split() for i, ln in enumerate(lines) if sentence_contains_term(ln, first)]
    local = [any(meaning_supported(w, a) for w in windows) for a in alts] if windows else [False] * len(alts)
    if all(local):
        return "full"
    if any(local):
        return "partial"
    words = normalize(transcript).split()
    return "global" if any(meaning_supported(words, a) for a in alts) else "none"


_FUNCTION = set("a an the and or but so if of to in on at for with by from as is are was were be been he she it they we i you "
                "his her its their our my your this that these those while when then than not no yes".split())


_STOP_EN = _FUNCTION | {"do", "does", "did", "one", "ones", "someone", "something", "up", "out", "off", "down", "over"}


def term_status(term: str, lines: list[str]) -> str:
    """"said": a line has every content word of the term; "split": every content word occurs in
    the lesson but never together (the teacher taught the words separately -- not an error);
    "absent": some content word never occurs in the lesson at all (the card's term is not what he said).
    A term written with alternatives ("log in / login") is judged by its best alternative: the slash is
    not a word he has to have said."""
    alternatives = [a.strip() for a in re.split(r"\s+/\s+|\s+vs\.?\s+", term, flags=re.I) if a.strip()]
    if len(alternatives) > 1:
        rank = {"said": 0, "split": 1, "absent": 2}
        return min((term_status(a, lines) for a in alternatives), key=rank.__getitem__)
    if any(sentence_contains_term(line, term) for line in lines):
        return "said"
    squashed = re.sub(r"[\s\-]+", "", term.lower())
    if len(squashed) >= 5 and any(squashed in re.sub(r"[\s\-]+", "", line.lower()) for line in lines):
        return "said"  # "flower bed" / "flowerbed"
    words = [w for w in re.split(r"[\s']+", term.lower()) if w and w not in _STOP_EN]
    text = "\n".join(lines)
    return "split" if all(sentence_contains_term(text, w) for w in words) else "absent"
