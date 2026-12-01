"""Recall check: did extraction cover the words the instructor taught in the lesson?

A model reads the transcript next to the list of cards made from it and names the taught words that no card
accounts for. The old version tried to find those words with a pattern over the transcript's line layout; the layout
changes from one transcription to the next (the word and its meaning on one line, or on two), so the pattern went
blind, and it could not tell a word from a category heading or from a story chunk. Deciding what the instructor
taught is a semantic judgement, so the model makes it, using the same definition of a card as the extraction prompt.

It is a smoke detector, never a gate: it only reports in the run log, and it never blocks, edits or deletes a card.
Every model call goes through gateway.call_chain over the WHOLE configured chain (the same loop as every other stage; this
module has no retry loop of its own -- it used to, over the first two models only, and never reached the third). An outage is waited
out for at most DEADLINE_SECONDS; if no model answered by then the check is skipped, the report carries the error, and the log
says why."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import List

from google.genai import types
from pydantic import BaseModel

from .languages import localize
from .taught import COMPARISON_HEAD, COMPARISON_TAIL, NOT_ENTRY_FUNCTION, STORY_ATTENTION
from . import audit
from .gateway import call_chain, make_client, max_settings
from .termkey import covered_by

REQUEST_TIMEOUT_MS = 240_000   # a call at thinking_level=high thinks longer than the 120 s this had
DEADLINE_SECONDS = 360         # how long an outage is waited out before the check is skipped

RECALL_SYSTEM = localize("""This is the transcript of one lesson from an {target}-vocabulary course, followed by the list of cards made from it, each marked (word) or (comparison). The instructor speaks {spoken} and teaches {target}. A lesson runs in this order: Vocabulary, Story, Deep Dive (grammar), Fine Line (differences between similar words, ending with an idiom), then Bear With Me (practice; ignore it).

Find the words and expressions he taught that no card accounts for.

Taught means: in Vocabulary, a word or expression he isolates and gives its {explain} meaning; in the Story, a word or expression he gives special attention to, going beyond the {explain} equivalent he gives while translating the sentence (he """) + STORY_ATTENTION + """). The name of a category he announces for the words that follow, and the words he explains only to translate that name, are not taught words. """ + NOT_ENTRY_FUNCTION + " " + COMPARISON_HEAD + " " + COMPARISON_TAIL + localize(""" A word he isolates in Vocabulary needs its own word card, even when a comparison card also covers it; a word he explains only inside a comparison, or in the idiom, needs no word card of its own.

A word card accounts for a word when the word is its term, or the same word in another form (an inflection, a spelling variant, or one of two expressions he explained together and the card joins in one term).

Answer only with the taught words that no card accounts for. For each: term (the word as he says it), line (the transcript line where he teaches it, copied exactly) and reason (one short {target} sentence saying why it is a taught word). If every taught word has a card, answer with an empty list. Never list a word merely because it appears in the transcript.""")


class Missed(BaseModel):
    term: str
    line: str
    reason: str


class Recall(BaseModel):
    missed: List[Missed]


@dataclass
class RecallReport:
    missed: list[tuple[str, str]] = field(default_factory=list)  # (term, reason): taught, but no card accounts for it
    lines: dict[str, str] = field(default_factory=dict)            # term -> the transcript line where the reviewer found it taught
    error: str | None = None                                       # set when the check could not run
    model: str | None = None

    def summary(self) -> str:
        if self.error:
            return f"  Recall check skipped (a smoke detector only; nothing was changed): {self.error}"
        if not self.missed:
            return "  Recall check (AI): every word the instructor taught has a card."
        words = "; ".join(f"{t} ({r})" if r else t for t, r in self.missed)
        return f"  \u26a0 Recall check (AI): {len(self.missed)} taught word(s) with no card: {words}"


def _is_comparison(it) -> bool:
    return getattr(it, "category", "") == "differences"


def _terms(items) -> list[str]:
    """The terms of the WORD cards: a comparison card does not account for a word he isolated in Vocabulary."""
    return [t for t in ((getattr(it, "term", "") or "").strip() for it in items if not _is_comparison(it)) if t]


def _cards_text(items) -> str:
    seen: set[tuple[str, str]] = set()
    lines: list[str] = []
    for it in items:
        t = (getattr(it, "term", "") or "").strip()
        kind = "comparison" if _is_comparison(it) else "word"
        if t and (t.lower(), kind) not in seen:
            seen.add((t.lower(), kind))
            lines.append(f"- {t} ({kind})")
    return "\n".join(lines)


def check_recall(transcript_text: str, items, course=None, log=print, models=None) -> RecallReport:
    """Which taught words no card accounts for (see the module docstring). Never raises."""
    lines = [x for x in (transcript_text or "").split("\n") if x.strip()]
    if not lines:
        return RecallReport(error="no transcript to check")
    try:
        if models is None:
            from .extractor import _get_models  # local import: extractor imports modules that may import this one
            models = _get_models(course)
        models = list(models)
        client = make_client()
    except Exception as e:  # noqa: BLE001 - a smoke detector must never break the run
        return RecallReport(error=repr(e)[:300])
    text = "CARDS:\n" + _cards_text(items) + "\n\nTRANSCRIPT:\n" + "\n".join(lines)
    try:
        schema_json = Recall.model_json_schema()
    except Exception:  # noqa: BLE001
        schema_json = str(Recall)
    audit.save("recall_request", {"label": "recall", "models_in_order": models,
                                  "timeout_ms": REQUEST_TIMEOUT_MS, "input_chars": len(text),
                                  "system_prompt": RECALL_SYSTEM, "schema": schema_json, "input_text": text})
    card_terms = _terms(items)

    def attempt(model: str) -> Recall:
        t0 = time.time()
        audit.event("attempt_start", stage="recall", model=model)
        try:
            r = client.models.generate_content(model=model, contents=text, config=types.GenerateContentConfig(
                system_instruction=RECALL_SYSTEM, response_mime_type="application/json", response_schema=Recall,
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS), **max_settings()))
            out = r.parsed if r.parsed is not None else Recall.model_validate(json.loads(r.text))
        except Exception as e:  # noqa: BLE001 - recorded, then the gateway decides what the failure means
            audit.event("attempt_end", stage="recall", model=model, ok=False, seconds=round(time.time() - t0, 2), error=repr(e)[:500])
            raise
        audit.event("attempt_end", stage="recall", model=model, ok=True, seconds=round(time.time() - t0, 2))
        return out

    try:
        used, out = call_chain(models, attempt, log, "recall", deadline_seconds=DEADLINE_SECONDS)
    except Exception as e:  # noqa: BLE001 - QuotaExhausted, an outage past the deadline, an unusable answer: the check is skipped
        audit.save("recall_FAILED", {"error": repr(e)[:500]})
        return RecallReport(error=str(e)[:300] or "no model available")
    audit.save("recall_response", {"stage": "recall", "model_used": used, "parsed": out})
    # the model may list a word a card does cover; the term match is a mechanical filter, never a verdict
    missed, dropped = [], []
    for x in out.missed:
        term = x.term.strip()
        if not term:
            continue
        hit = next((t for t in card_terms if covered_by(term, t)), None)
        if hit is None:
            missed.append((term, x.reason.strip()))
        else:
            dropped.append({"term": term, "covered_by_card": hit})
    audit.event("recall_filtered", model_used=used, raw=len(out.missed), kept=[t for t, _r in missed], dropped=dropped)
    return RecallReport(missed=missed, model=used, lines={x.term.strip(): x.line.strip() for x in out.missed})
