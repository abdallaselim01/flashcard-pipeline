"""Candidate words: the CODE, not the model, enumerates the places where the instructor may be teaching a word.

Why: extraction used to be the only thing that decided both WHICH words the lesson teaches and which of them
become cards, in one hidden probabilistic pass. Run to run it dropped different words (the same lesson gave 41
to 47 words on the same model, at any temperature), and nothing could tell a word that was weighed and rejected
from one that was never seen. Finding the candidates is structural, not linguistic: the instructor's layout is
regular -- a vocabulary entry is the English word on its own line, repeated on the next line, then its Arabic
meaning ("Cashier" / "cashier" / "..."), and a story word is glossed inline ("X <means> ..."), often after the
label "word". So the code lists them all (with ids), and coverage.py makes the model decide EVERY one of them.

A candidate is only a place to look at, never a card by itself: a rejected one is recorded with its reason."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .grounding import contains_phrase, normalize

_EN_LINE = re.compile(r"^[A-Za-z][A-Za-z'\u2019\- ]{1,40}$")
_ARABIC = re.compile(r"[\u0600-\u06FF]")
_GLOSS = re.compile(
    r"(?<![A-Za-z])([A-Za-z][A-Za-z'\u2019\-]*(?: [A-Za-z][A-Za-z'\u2019\-]*){0,2})\s*[\u060c,]?\s*"
    r"(?:\u064a\u0639\u0646\u064a|\u0645\u0639\u0646\u0627\u0647\u0627|\u0645\u0639\u0646\u0627\u0647)"
)
_CALLED = re.compile(  # "... is called X": he names a thing or an action after explaining it
    r"(?:\u0627\u0633\u0645\u0647|\u0627\u0633\u0645\u0647\u0627)\s+"
    r"([A-Za-z][A-Za-z'\u2019\-]*(?: [A-Za-z][A-Za-z'\u2019\-]*){0,2})"
)
_LINE = re.compile(  # "Discount <meaning>." / "Website: <meaning>": English glued to its Arabic, no comma between
    r"(?:^|[\u060c,]\s*)[\"\u201c]?([A-Za-z][A-Za-z'\u2019\-]*(?: [A-Za-z][A-Za-z'\u2019\-]*){0,3})[\"\u201d]?\s*:?\s*"
    r"(?=[\u0621-\u064A])"  # an Arabic LETTER (the Arabic comma U+060C is in the wider block: not a meaning)
)
_LABEL = "\u0643\u0644\u0645\u0629"  # the instructor's label: "the word X ..."
_UNDER_LINES = 8  # an entry's explanation: how many lines after it a gloss still counts as "under" it


@dataclass
class Candidate:
    id: str
    term: str
    kind: str        # "block": a 3-line vocabulary entry | "line": English glued to its Arabic | "inline": glossed in a sentence
    labelled: bool   # the instructor says the label right before it
    under: str       # the vocabulary entry he was explaining when he said it ("" if none)
    context: str     # the transcript lines around it
    line: int


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip(" .,'\"")


def enumerate_candidates(transcript_text: str, rules_marker: str = "") -> list[Candidate]:
    """Every block entry and inline gloss before the deep-dive (rules) section, in transcript order, once per term.
    `rules_marker` is that section's name as he says it; its LAST mention opens it (earlier ones are previews)."""
    lines = [ln.strip() for ln in (transcript_text or "").splitlines() if ln.strip()]
    end = len(lines)
    if rules_marker:
        wanted = normalize(rules_marker)
        hits = [i for i, ln in enumerate(lines) if contains_phrase(normalize(ln), wanted)]
        if hits:
            end = hits[-1]
    out: list[Candidate] = []
    seen: set[str] = set()
    under, under_line = "", -10**9

    def add(term: str, kind: str, labelled: bool, i: int, context: str) -> None:
        k = _key(term)
        if k and k not in seen:
            seen.add(k)
            near = under if i - under_line <= _UNDER_LINES else ""
            out.append(Candidate(f"c{len(out) + 1:02d}", term.strip(), kind, labelled, near, context, i))

    i = 0
    while i < end:
        ln = lines[i]
        if i + 2 < end and _EN_LINE.match(ln) and _key(lines[i + 1]) == _key(ln) and _ARABIC.search(lines[i + 2]):
            under, under_line = ln, i
            add(ln, "block", False, i, "\n".join(lines[i:i + 6]))
            i += 2
            continue
        for m in _GLOSS.finditer(ln):
            labelled = ln[:m.start()].rstrip().endswith(_LABEL)
            add(m.group(1), "inline", labelled, i, "\n".join(lines[max(0, i - 1):i + 3]))
        for m in _CALLED.finditer(ln):
            add(m.group(1), "inline", False, i, "\n".join(lines[max(0, i - 1):i + 3]))
        for m in _LINE.finditer(ln):
            add(m.group(1), "line", False, i, "\n".join(lines[max(0, i - 1):i + 4]))
        i += 1
    return out
