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
from .languages import CALLED_CUES, GLOSS_CUES, IS_ARABIC, SCRIPT, SCRIPT_RE, WORD_LABELS

_EN_LINE = re.compile(r"^[A-Za-z][A-Za-z'\u2019\- ]{1,40}$")
_TERM = r"([A-Za-z][A-Za-z'\u2019\-]*(?: [A-Za-z][A-Za-z'\u2019\-]*){0,%d})"
_NEVER = re.compile(r"(?!)")


def _cued(pattern: str, cues: tuple[str, ...]) -> re.Pattern:
    """`pattern` with its {cues} filled in; matches nothing when the language has no cue words configured."""
    return re.compile(pattern.replace("{cues}", "|".join(map(re.escape, cues))), re.I) if cues else _NEVER


_GLOSS = _cued(r"(?<![A-Za-z])" + _TERM % 2 + "\\s*[\u060c,]?\\s*(?:{cues})", GLOSS_CUES)
_CALLED = _cued(r"(?:{cues})\s+" + _TERM % 2, CALLED_CUES)  # "... is called X": he names a thing after explaining it
_LINE = re.compile(  # "Discount <meaning>." / "Website: <meaning>": the term glued to its meaning, no comma between
    r"(?:^|[\u060c,]\s*)[\"\u201c]?" + _TERM % 3 + r"[\"\u201d]?\s*:?\s*"
    # a LETTER of the explanation script (a comma of that script is not a meaning); needs a script of its own
    + (r"(?=[\u0621-\u064A])" if IS_ARABIC else rf"(?=[{SCRIPT}])")
) if SCRIPT else _NEVER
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


def _is_meaning(line: str, term: str) -> bool:
    return bool(SCRIPT_RE.search(line)) if SCRIPT_RE else _key(line) != _key(term)


def _after_label(term: str) -> tuple[str, bool]:
    """In a Latin-script explanation language the label ("the word X") is caught together with the term: cut it off."""
    if not SCRIPT_RE and WORD_LABELS:
        cut = re.match(r"(?i).*\b(?:%s)\s+(?=\S)" % "|".join(map(re.escape, WORD_LABELS)), term)
        if cut:
            return term[cut.end():], True
    return term, False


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
        if i + 2 < end and _EN_LINE.match(ln) and _key(lines[i + 1]) == _key(ln) and _is_meaning(lines[i + 2], ln):
            under, under_line = ln, i
            add(ln, "block", False, i, "\n".join(lines[i:i + 6]))
            i += 2
            continue
        for m in _GLOSS.finditer(ln):
            labelled = bool(WORD_LABELS) and ln[:m.start()].rstrip().endswith(WORD_LABELS)
            term, said = _after_label(m.group(1))
            add(term, "inline", labelled or said, i, "\n".join(lines[max(0, i - 1):i + 3]))
        for m in _CALLED.finditer(ln):
            add(m.group(1), "inline", False, i, "\n".join(lines[max(0, i - 1):i + 3]))
        for m in _LINE.finditer(ln):
            add(m.group(1), "line", False, i, "\n".join(lines[max(0, i - 1):i + 4]))
        i += 1
    return out
