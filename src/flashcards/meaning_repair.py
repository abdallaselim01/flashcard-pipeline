"""
Gloss selection: which of the instructor's Arabic statements becomes a card's meaning.

The same term often gets an Arabic equivalent in several places: a teaching statement about the word
("She says 'We're late' فاتنا الميعاد ... اكتبها عندك") and the running translation of the story sentence
that contains it ("We're late, يعني إحنا اتأخرنا، خلاص."). Both really are his words, so the authenticity
check in grounding.py passes either, and which one reached the card used to depend on the model's mood inside
the big four-task extraction call: the same lesson gave three different cards in three runs.

The job is split by who is better at it (README, "Design rule: who does what"):

  * the MODEL does the linguistic judgment only: for every term it lists EVERY statement of his and classifies
    each one (teaching vs. running translation, flagged or not, literal vs. figurative, and whether the card
    needs a changed FORM of his words -- tense/number);
  * CODE does the rest, deterministically: it checks every excerpt against the transcript, ranks the survivors
    (figurative before literal, then flagged > teaching > translation, then the earliest in the transcript),
    takes the first and COPIES his words from the transcript itself (`grounding.locate`), so a model never
    writes the card's text unless it declares a change of form. The choice and the copy are plain, testable code.

It runs over every vocabulary item (`select_all`), and the same engine is the self-healing repair of meanings
the transcript does not back up (the default mode, used by scripts/repair_existing_unverified.py):

  * one call per round, temperature 0; round 2 re-asks only the terms still unsettled, with the exact problem;
  * what is STILL unverified afterwards is not turned into a card (meaning = the teacher's words); the terms are
    logged and written to data/skipped_unverified/<video>.json so a later replay can retry them;
  * a verified gloss is never made worse: when the model returns nothing usable the card keeps what it had.

Outages: by default nothing is dropped when no model could be reached (tag and keep). The pipeline passes
`strict=True` so an outage raises and its outer retry waits for the model instead of silently skipping the
selection.
"""
from __future__ import annotations
from . import settings

from .languages import localize
from .gateway import QuotaExhausted, make_client, max_settings
from .models import REQUEST_TIMEOUT_MS, active_key

import json
import time
from pathlib import Path

from google.genai import types
from pydantic import BaseModel

from .grounding import contains_phrase, find_phrase, ground_items, locate, normalize, words_covered

SKIPPED_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "skipped_unverified"
ROUNDS = settings.get("meaning_repair.rounds")
BATCH = settings.get("meaning_repair.batch")


class Statement(BaseModel):
    source: str = ""         # his consecutive words, copied from the transcript as captioned
    role: str = "teaching"   # "teaching" | "translation"
    flagged: bool = False    # he explicitly points at this statement ("اكتبها عندك")
    literal: bool = False    # explains only the plain word-for-word sense while an idiomatic/figurative one exists
    normalized: bool = False  # the card needs a changed FORM of one of his words (tense/number), not just his words
    meaning: str = ""        # only when `normalized`: the source with just that change of form applied
    extra: str = ""          # what he says about the term besides its meaning (origin, forms, a preposition ...): the card's note


class RepairEntry(BaseModel):
    term: str
    statements: list[Statement] = []


class RepairResult(BaseModel):
    entries: list[RepairEntry] = []


GLOSS_HEAD = localize("""\

GLOSS TASK (this replaces the extraction task for this message). The terms below are already chosen as \
cards. For EACH term list, as `statements`, EVERY place in the transcript where the instructor himself gives \
its {explain} meaning. Do NOT decide which one is best: code ranks them. For each statement return:
""")

STATEMENT_FIELDS = localize("""\
- `source`: the consecutive words of the transcript that ARE the term's {explain} meaning, copied CHARACTER FOR CHARACTER \
  in the caption's own spelling (do not fix, complete or reword anything inside it). ONLY the meaning: his {explain} \
  equivalent of the term, from its first word to its last. A meaning of several words stays whole [[(يتسلل إلى)||]], and \
  two equivalents he gives side by side stay together. Never a lead-in whose only job is to announce the meaning, such as \
  [[يعني or معناه / معناها||"it means"]], and never what he adds about the term (that goes in `extra`). When he gives the meaning \
  only inside the running translation of a story or example sentence, `source` is just the words of that translation that \
  render the term [[(he translates "he swiped his card proudly" as "مرر بطاقته بفخر": for swiped, `source` is "مرر", and \
  `normalized` covers the change of form)||(`normalized` covers any change of form)]], never the whole translated sentence. Use the context: choose the words that \
  really carry the meaning of THIS term, nothing before them and nothing after them;
- `extra`: only when he says something ABOUT the term besides its meaning, in the same passage: where it comes from \
  [[("جاية من bake")||]], its past or other forms, the preposition it takes, a spelling or pronunciation remark, a usage \
  caution, how it differs from the related words of its family that he explains under it (what he says about \
  pack and package under packaging), that the word is already used in {explain}. Copied CHARACTER FOR CHARACTER like `source` (consecutive words of the \
  transcript, no lead-in, nothing reworded); it must never repeat the words of `source`. Leave it empty when he adds nothing;
- `role`: "teaching" when the {explain} is said ABOUT the term as a lesson item: he isolates the term, defines \
  it or comments on it (an entry of the vocabulary list, "the word X means ...", a recap sentence about X, \
  a heading and its {explain} name); "translation" when the {explain} is just the running translation of a story \
  or example sentence that merely contains the term (he reads an {target} chunk, then translates the whole \
  chunk);
- `literal`: true when this statement explains only the plain, word-for-word or concrete sense of an \
  expression that ALSO has an idiomatic/figurative sense which he states separately (list both, mark the \
  concrete one literal); false otherwise, including for every ordinary word;
- `flagged`: true ONLY when he explicitly points at that very statement as the one to remember or write \
  down [[(for example "ودي كلمة جديدة ... اكتبها عندك", "خد بالك منها")||(for example "write this one down")]];
- `normalized`: true ONLY when the card needs a changed FORM of one of his words: the tense/number \
  normalization the rules above require [[(a past "سكب" becomes "يسكب", a plural "التوابل" becomes "تابل")||(a past tense becomes the present, a plural becomes the singular)]]. \
  Spelling, dialect and caption respelling are never a reason: code copies his words from the transcript \
  exactly, so never put a formal word in place of his colloquial one;
- `meaning`: only when `normalized` is true: the source with just that change of form applied (same words, \
  no paraphrase); otherwise leave it empty.
""")

GLOSS_TAIL = localize("""\
A term may have one statement or several. If he never gives an {explain} meaning for the term (it may be a word he \
does not teach at all, or one that was misheard) return an empty list; never invent or translate a meaning \
yourself. A term that comes with a `problem` was rejected last round for that reason: fix it. Return one \
entry per term, using the term exactly as given.
""")

GLOSS_TASK = GLOSS_HEAD + STATEMENT_FIELDS + GLOSS_TAIL


def _problem(s: Statement, hay: str) -> str:
    """Why code does not accept this statement ('' = acceptable): the excerpt must really be in the transcript.
    Whether his words need a changed form is the model's judgment (`normalized`); everything else is copied."""
    src = (s.source or "").strip()
    if not src:
        return "an empty source"
    if not contains_phrase(hay, normalize(src)):
        return "the source is not a consecutive excerpt of the transcript"
    extra = (s.extra or "").strip()
    if extra and not contains_phrase(hay, normalize(extra)):
        return "the extra is not a consecutive excerpt of the transcript (copy it exactly, or leave it empty)"
    if s.normalized and not (s.meaning or "").strip():
        return "normalized, but the normalized meaning is missing"
    return ""


def pick(statements: list[Statement], hay: str) -> tuple[Statement | None, str]:
    """The ONE statement that becomes the meaning, chosen by rule: the figurative sense of an idiom before its
    literal one, then flagged, then teaching, then translation; within a rank the earliest in the transcript. Returns (statement, '') or (None, why nothing was usable)."""
    ranked, why = [], []
    for s in statements:
        problem = _problem(s, hay)
        if problem:
            why.append(problem)
            continue
        rank = 0 if s.flagged else (1 if (s.role or "").strip().lower() == "teaching" else 2)
        ranked.append((1 if s.literal else 0, rank, find_phrase(hay, normalize(s.source)), s))
    if ranked:
        ranked.sort(key=lambda t: t[:3])
        return ranked[0][3], ""
    return None, "; ".join(dict.fromkeys(why)) or "none of his statements was given"


def apply_statement(it, chosen: Statement, transcript_text: str) -> None:
    """Puts the chosen statement on the item. Code copies: his own words from the transcript. Only a declared
    change of form (tense/number) keeps the model's text, and only when it really differs from his words."""
    literal = locate(transcript_text, chosen.source) or chosen.source.strip()
    changed_form = chosen.normalized and not words_covered(chosen.meaning, literal)
    it.meaning_source, it.meaning = literal, (chosen.meaning.strip() if changed_form else literal)
    extra = (chosen.extra or "").strip()
    it.notes = (locate(transcript_text, extra) or extra) if extra else ""  # his words about the term: the card's one note
    ground_items([it], transcript_text)  # sets verified / reworded on this item
    if it.meaning_status == "reworded" and changed_form:
        it.meaning_status = "verified"  # the model's judgment: his words, in the required form


def order_by_transcript(items: list, transcript_text: str) -> None:
    """Puts the cards in the order the lesson teaches them, in place: a stable sort on where each item's meaning is
    stated in the transcript. A word found late by a second pass (or listed late by the model) so lands where the
    instructor taught it, not at the end. Items without a locatable statement keep their relative order, after."""
    hay = normalize(transcript_text or "")
    keyed = []
    for i, it in enumerate(items):
        src = normalize(getattr(it, "meaning_source", "") or "")
        pos = find_phrase(hay, src) if src else -1
        keyed.append(((0, pos) if pos >= 0 else (1, i), i, it))
    keyed.sort(key=lambda t: (t[0], t[1]))
    items[:] = [t[2] for t in keyed]


def _call(client, models, system_prompt, contents, log):
    """One call through the shared chain; None when every model failed (see the module docstring for what the
    caller then does)."""
    from .extractor import call_chain  # local import: extractor imports this module

    def attempt(m):
        resp = client.models.generate_content(
            model=m, contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt, response_mime_type="application/json",
                response_schema=RepairResult, temperature=0.0,
                **max_settings(),
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS)))
        parsed = resp.parsed
        if parsed is None:
            parsed = RepairResult.model_validate(json.loads(resp.text))
        return parsed

    try:
        result = call_chain(models, attempt, log, "gloss")[1]
    except QuotaExhausted:
        raise
    except RuntimeError:
        return None
    return result


def repair_and_filter(course, items: list, transcript_text: str, log=print, video_id: str | None = None,
                      select_all: bool = False, strict: bool = False) -> list[str]:
    """Selects the meaning of vocabulary items from the instructor's own statements, in place, and REMOVES the
    items that stay unverified. `select_all`: every vocabulary item (the pipeline); otherwise only the
    unverified/reworded ones (self-healing). `strict`: raise instead of failing open when no model answers.
    Returns the terms that were removed."""
    if not (course.ground_meanings and transcript_text and items):
        return []

    def vocabulary():
        return [it for it in items if getattr(it, "category", "vocabulary") == "vocabulary"]

    def unsettled():
        return [it for it in vocabulary() if getattr(it, "meaning_status", "") in ("unverified", "reworded")]

    first = vocabulary() if select_all else unsettled()
    if not first:
        return []

    api_key = active_key()
    if not api_key:
        return []
    from .extractor import _get_models

    client = make_client()
    models = _get_models(course)
    hay = normalize(transcript_text)
    system_prompt = course.system_prompt + "\n" + GLOSS_TASK
    problems: dict[int, str] = {}
    answered = False

    for rnd in range(1, ROUNDS + 1):
        todo = first if rnd == 1 else unsettled()
        if not todo:
            break
        log(f"  {'Gloss selection' if select_all and rnd == 1 else 'Meaning repair'} round {rnd}: {len(todo)} term(s) ...")
        for start in range(0, len(todo), BATCH):
            chunk = todo[start:start + BATCH]
            payload = [{"term": it.term, **({"problem": problems[id(it)]} if id(it) in problems else {})}
                       for it in chunk]
            contents = f"Transcript:\n{transcript_text}\n\nTerms:\n" + json.dumps(payload, ensure_ascii=False)
            result = _call(client, models, system_prompt, contents, log)
            if result is None:
                if strict:
                    raise RuntimeError("gloss selection: every model failed")
                continue
            answered = True
            by_term = {e.term.strip().lower(): e for e in result.entries}
            for it in chunk:
                entry = by_term.get(it.term.strip().lower())
                chosen, why = pick(entry.statements if entry else [], hay)
                if chosen is None:
                    problems[id(it)] = why
                    continue  # the card keeps what it had; round 2 retries it if it is still unsettled
                before = (it.meaning, it.meaning_source)
                apply_statement(it, chosen, transcript_text)
                if (it.meaning, it.meaning_source) != before:
                    kind = "teaching" if (chosen.role or "").strip().lower() == "teaching" else "translation"
                    log(f"    selected: {it.term!r} -> {it.meaning!r} [{kind}{', flagged' if chosen.flagged else ''}]"
                        + (f" | note: {it.notes!r}" if it.notes else ""))

    leftover = [it for it in vocabulary() if getattr(it, "meaning_status", "") == "unverified"]
    if not leftover or not answered:
        if leftover:
            log(f"    \u26a0 repair unavailable -- keeping {len(leftover)} unverified item(s) tagged 'meaning-unverified'.")
        return []

    removed = [it.term for it in leftover]
    drop = {id(it) for it in leftover}
    items[:] = [it for it in items if id(it) not in drop]
    log(f"    \u26a0 not created -- no checkable Arabic meaning from the instructor for: {removed}")
    try:
        SKIPPED_DIR.mkdir(parents=True, exist_ok=True)
        name = video_id or time.strftime("%Y%m%d_%H%M%S")
        (SKIPPED_DIR / f"{name}.json").write_text(
            json.dumps({"course": course.id, "skipped_terms": removed}, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return removed
