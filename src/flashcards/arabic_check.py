"""Arabic check: a second, independent reading of the Arabic text of the cards, before anything is pushed.

Why it exists: the cards copy a transcript made by speech recognition, and the one extraction call that writes them also
has to notice the words recognition got wrong and put every verb meaning in its base form. Since the single-call
extraction nothing read its work afterwards (the old proofreading, grounding and gloss-selection stages do not run on
these cards), so the model that missed a misheard word was the only one that could have caught it.

Whether an Arabic word is the one the teacher said is a semantic judgement, so a model makes it, with the whole
transcript in front of it. The code only carries the result, and only an edit of the narrow shape it is allowed to
make: an Arabic word (or the same number of Arabic words, at most three) replaced by another, in the card the model
named. English text is never edited. Every edit, applied or refused, is logged and saved in the run's audit trail.

Part of PHASE 1 (pipeline._extract_and_push): fail-closed like the extraction. When no model can answer, the run stops
before Anki and running the lesson again resumes from the cache."""
from __future__ import annotations
from . import settings

import json
import re
from typing import List

from pydantic import BaseModel, Field

from .languages import EXPLANATION_LANGUAGE, SCRIPT, localize
from . import audit
from .extractor import ExtractionOutcome, RuleItem, _get_models
from .gateway import make_client
from .single_extract import _call

MAX_WORDS = settings.get("arabic_check.max_words")
KINDS = ("misheard", "base_form")
_LATIN = re.compile(r"[A-Za-z]")

SYSTEM = localize("""\
You are the second, independent reader of flashcards made from the speech-recognition transcript of <<an {dialect}||a>> teacher's {target} lesson. He teaches in {spoken} and switches to {target} constantly. A first pass wrote the cards by copying and condensing his words. You are given the whole transcript and the cards, and you report corrections of exactly two kinds, nothing else.

1. MISHEARD WORD. The transcript was produced by speech recognition and the cards copy it. <<{dialect}||colloquial>> speech pronounces some letters differently from how they are written [[(for example the letter qaf is often spoken as a glottal stop)||]], so recognition sometimes writes a different real word, or a non-word, with similar letters or sounds. Check every {explain} word of every field of every card against its context: the {target} term it explains, the sentence around it, the contrast the teacher draws, and what he says elsewhere in the transcript. Report a word only when you are confident it is not the word he said and you can say which word he did say. A word that is merely unusual, colloquial or dialectal is not wrong.

2. BASE FORM. When the term of a word card is a verb, a phrasal verb or an expression that starts with a verb, its `meaning` must be the simple present, third person masculine singular, even when the teacher said the past tense, the imperative or a noun for a sentence in the story. Report a `meaning` that is in another form and give the present form of the same verb. Do not change the meaning of any other kind of term, and do not use this kind for a `note`.

Rules for every correction: `card` is the card's id exactly as given. `wrong` is the word exactly as it is written in the card, and `right` replaces it with the same number of words, at most three. Both are {explain} only: never report {target} text. Change nothing else: not spelling, punctuation, style, dialect, grammar, wording, order or length. If a card has nothing to correct, report nothing for it: an empty list is the usual, valid answer. When unsure, report nothing.
""")


class Fix(BaseModel):
    card: str = Field(description="The id of the card, exactly as given.")
    kind: str = Field(description='"misheard" or "base_form".')
    wrong: str = Field(description="The word or short phrase exactly as written in the card.")
    right: str = Field(description="What replaces it: the same number of words, at most three.")
    why: str = Field(description="One short sentence: the word he actually said, or the form the meaning had.")


class Review(BaseModel):
    fixes: List[Fix]


def _cards(outcome: ExtractionOutcome) -> dict:
    cards = {f"c{n}": it for n, it in enumerate(outcome.items, 1)}
    cards.update({f"r{n}": r for n, r in enumerate(outcome.rules, 1)})
    return cards


def _payload(cards: dict) -> list[dict]:
    out = []
    for cid, c in cards.items():
        if isinstance(c, RuleItem):
            out.append({"id": cid, "kind": "rule", "topic": c.sub_topic, "text": c.explanation})
        elif c.category == "differences":
            out.append({"id": cid, "kind": "comparison", "words": c.term, "text": c.body})
        else:
            out.append({"id": cid, "kind": "word", "term": c.term, "meaning": c.meaning, "note": c.notes})
    return out


def _label(card) -> str:
    return card.sub_topic if isinstance(card, RuleItem) else card.term


def shape_problem(fix: Fix) -> str:
    """'' when the correction has the shape the code may carry out, whatever card it names; otherwise why it is refused."""
    wrong, right = fix.wrong.strip(), fix.right.strip()
    if fix.kind not in KINDS:
        return f"unknown kind {fix.kind!r}"
    if not wrong or not right or wrong == right:
        return "empty or unchanged"
    # by script only when the two languages differ in script; otherwise _problem protects the card's own term
    if SCRIPT and (_LATIN.search(wrong) or _LATIN.search(right)):
        return localize("{target} text is never edited")
    words = len(wrong.split())
    if words != len(right.split()) or words > MAX_WORDS:
        return f"not a word-for-word replacement of at most {MAX_WORDS} words"
    return ""


def replace_word(text: str, wrong: str, right: str) -> tuple[str, int]:
    """`wrong` replaced by `right` wherever it stands as a whole word; returns the new text and how many places changed."""
    return re.compile(r"(?<!\w)" + re.escape(wrong.strip()) + r"(?!\w)").subn(lambda _m: right.strip(), text)


def _problem(card, fix: Fix) -> str:
    """'' when the correction may be carried out on this card; otherwise why it is refused."""
    if card is None:
        return "no such card"
    problem = shape_problem(fix)
    if not problem and fix.kind == "base_form" and (isinstance(card, RuleItem) or card.category != "vocabulary"):
        problem = "a base form applies to the meaning of a word card only"
    if not problem and not SCRIPT and not isinstance(card, RuleItem):
        if re.search(r"(?<!\w)" + re.escape(fix.wrong.strip()) + r"(?!\w)", card.term, re.I):
            problem = localize("{target} text is never edited")
    return problem


def _replace(card, fix: Fix) -> int:
    """Replaces the whole word everywhere the card holds it (a comparison keeps its text twice: body and parts); returns
    how many places changed."""
    count = 0

    def sub(text: str) -> str:
        nonlocal count
        new, n = replace_word(text, fix.wrong, fix.right)
        count += n
        return new

    if isinstance(card, RuleItem):
        card.explanation = sub(card.explanation)
    elif fix.kind == "base_form":
        card.meaning = sub(card.meaning)
    else:
        card.meaning, card.notes, card.body = sub(card.meaning), sub(card.notes), sub(card.body)
        for part in card.compare:
            part.definition, part.gloss = sub(part.definition), sub(part.gloss)
    return count


def apply_fixes(cards: dict, fixes: list[Fix]) -> list[dict]:
    """Carries out the corrections whose shape is allowed, in place; one record per correction, applied or refused."""
    records = []
    for fix in fixes:
        card = cards.get(fix.card.strip())
        problem = _problem(card, fix)
        if not problem and not _replace(card, fix):
            problem = "the word is not in the card"
        records.append({"card": _label(card) if card is not None else fix.card, "kind": fix.kind, "wrong": fix.wrong,
                        "right": fix.right, "why": fix.why, "applied": not problem, "refused": problem})
    return records


def check_arabic(course, outcome: ExtractionOutcome, transcript_text: str, log=print) -> list[dict]:
    """Reads every card's Arabic against the transcript and carries out the corrections (see the module docstring).
    Raises when no model can answer."""
    cards = _cards(outcome)
    lines = [x for x in (transcript_text or "").split("\n") if x.strip()]
    text = "TRANSCRIPT:\n" + "\n".join(lines) + "\n\nCARDS:\n" + json.dumps(_payload(cards), ensure_ascii=False, indent=1)
    model, res = _call(make_client(), _get_models(course), SYSTEM, Review, text, log, "arabic_check")
    records = apply_fixes(cards, res.fixes)
    for r in records:
        if r["applied"]:
            log(f"  {EXPLANATION_LANGUAGE} check: fixed {r['card']!r}: {r['wrong']!r} -> {r['right']!r} [{r['kind']}] ({r['why']})")
        else:
            log(f"  \u26a0 {EXPLANATION_LANGUAGE} check: refused a correction for {r['card']!r} ({r['refused']}): {r['wrong']!r} -> {r['right']!r}")
    applied = sum(1 for r in records if r["applied"])
    log(f"  {EXPLANATION_LANGUAGE} check: {len(cards)} card(s) read, {applied} correction(s) applied" + (f", {len(records) - applied} refused." if len(records) > applied else "."))
    audit.save("arabic_check_applied", records)
    audit.event("arabic_check_done", cards=len(cards), applied=applied, refused=len(records) - applied, model_used=model)
    return records
