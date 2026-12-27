"""Closed-list coverage: the model decides EVERY candidate the code found (candidates.py), and nothing slips through.

The decision per candidate (`card` + a short reason) is recorded in the run log, so a word is never silently
missing: it either became a card, or was rejected with a reason you can read. Three steps, run after extraction:

  1. decide    -- every candidate gets a decision from the model; a candidate left unanswered is asked again
                  (only the unanswered ones), like gloss selection's `strict`; still unanswered -> the run stops.
  2. drop      -- an extracted vocabulary item whose own candidate was decided `card = false` is removed
                  (a plain gloss given while translating a sentence is not a card).
  3. create    -- a candidate decided `card = true` that no item covers gets its item, made by the model under the
                  same rules as extraction (course.system_prompt); one item per requested word, asked again if missing.

Words that follow no regular layout (so are not candidates) are untouched: they stay as extraction and the
completeness pass found them. A course opts in with CourseProfile.candidate_rules (the decision criteria)."""
from __future__ import annotations
from . import settings

import json

from google.genai import types
from pydantic import BaseModel

from .candidates import Candidate, enumerate_candidates
from .extractor import MissingVocabResult, VocabItem, _get_models
from .gateway import call_chain, make_client, max_settings
from .models import REQUEST_TIMEOUT_MS
from .termkey import terms_match

BATCH = settings.get("coverage.batch")   # candidates per decision call
ROUNDS = settings.get("coverage.rounds")   # asks per step before giving up on what is still unanswered


class Decision(BaseModel):
    id: str
    card: bool
    reason: str = ""


class DecisionResult(BaseModel):
    decisions: list[Decision]


def covers(item_term: str, cand_term: str) -> bool:
    """Loose: the item is about that candidate (inflection, spacing, one is a part of the other: 'sneak into')."""
    a, b = item_term.strip().lower(), cand_term.strip().lower()
    if not a or not b:
        return False
    if terms_match(a, b):
        return True
    wa, wb = a.split(), b.split()
    if len(wb) > 1 and any(terms_match(a, w) for w in wb):
        return True
    return len(wa) > 1 and any(terms_match(b, w) for w in wa)


def _generate(course, system_prompt, contents, schema, temperature, log, label):
    client = make_client()

    def attempt(model_name):
        response = client.models.generate_content(
            model=model_name, contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt, response_mime_type="application/json",
                response_schema=schema, temperature=temperature,
                **max_settings(),
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS)))
        return response.parsed or schema.model_validate(json.loads(response.text))

    return call_chain(_get_models(course), attempt, log, label)[1]


def _ask_decisions(course, batch: list[Candidate], log) -> list[Decision]:
    payload = [{"id": c.id, "term": c.term, "kind": c.kind, "labelled": c.labelled, "under": c.under,
                "context": c.context} for c in batch]
    contents = "CANDIDATES (decide every one, by id):\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    return _generate(course, course.candidate_rules, contents, DecisionResult, 0.0, log, "coverage").decisions


def _ask_items(course, title: str, transcript_text: str, terms: list[str], log) -> list[VocabItem]:
    listing = "\n".join(f"- {t}" for t in terms)
    contents = (f"Lesson title: {title}\n\nTranscript:\n{transcript_text}\n\n--- TASK ---\n"
                "Create one vocabulary item (category=\"vocabulary\") for EACH of the words or expressions below, which "
                "the instructor teaches in this lesson, applying the same rules as the system instructions (term "
                "correction, the meaning format, the example rule, caption garbling). Return exactly one item per "
                f"word listed, and nothing else:\n{listing}\n")
    return _generate(course, course.system_prompt, contents, MissingVocabResult, 0.2, log, "coverage-items").missing_items


def decide(course, cands: list[Candidate], log=print) -> dict[str, Decision]:
    decisions: dict[str, Decision] = {}
    pending = list(cands)
    for _ in range(ROUNDS):
        for i in range(0, len(pending), BATCH):
            asked = {c.id for c in pending[i:i + BATCH]}
            for d in _ask_decisions(course, pending[i:i + BATCH], log):
                if d.id in asked:
                    decisions[d.id] = d
        pending = [c for c in cands if c.id not in decisions]
        if not pending:
            return decisions
        log(f"  coverage: no decision yet for {[c.term for c in pending]} -- asking again")
    raise RuntimeError(f"coverage: the model gave no decision for {[c.term for c in pending]}")


def create(course, title: str, transcript_text: str, terms: list[str], log=print) -> list[VocabItem]:
    made: list[VocabItem] = []
    pending = list(terms)
    for _ in range(ROUNDS):
        for it in _ask_items(course, title, transcript_text, pending, log):
            if any(covers(it.term, t) for t in pending) and not any(covers(it.term, m.term) for m in made):
                made.append(it)
        pending = [t for t in pending if not any(covers(m.term, t) for m in made)]
        if not pending:
            return made
    log(f"  \u26a0 coverage: could not make items for {pending}")
    return made


def apply_coverage(course, title: str, transcript_text: str, items: list[VocabItem], log=print) -> list[VocabItem]:
    """The items after coverage: rejected glosses dropped, decided-but-missing words created."""
    if not getattr(course, "candidate_rules", ""):
        return items
    marker = next((spoken for kind, spoken in course.announced_sections if kind == "rules"), "")
    cands = enumerate_candidates(transcript_text, marker)
    if not cands:
        log("  Coverage: no candidates found in the transcript layout (nothing to decide).")
        return items
    decisions = decide(course, cands, log)
    kept, dropped = [], []
    for it in items:
        mine = [c for c in cands if it.category == "vocabulary" and terms_match(it.term, c.term)]
        if mine and not any(decisions[c.id].card for c in mine):
            dropped.append(it.term)
        else:
            kept.append(it)
    need: list[str] = []
    for c in cands:
        if decisions[c.id].card and not any(covers(it.term, c.term) for it in kept) \
                and not any(terms_match(c.term, n) for n in need):
            need.append(c.term)
    created = create(course, title, transcript_text, need, log) if need else []
    skipped = [f"{c.term} ({decisions[c.id].reason or 'no reason given'})" for c in cands if not decisions[c.id].card]
    log(f"  Coverage: {len(cands)} candidates -> {len(cands) - len(skipped)} card, {len(skipped)} skipped; "
        f"dropped {len(dropped)} extracted gloss(es) {dropped}; created {len(created)} {[it.term for it in created]}")
    if skipped:
        log("    skipped: " + "; ".join(skipped))
    return kept + created
