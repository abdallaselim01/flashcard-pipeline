"""Completion pass: a taught word that extraction missed gets its card BEFORE the cards are pushed.

Why it exists: the lesson is extracted in one long call, and a model reading a long transcript sometimes skips a word the
instructor taught (seen on three runs over two lessons). Nothing used to put it right: the recall check named the miss
after the cards were already saved, and only reported it. Deciding what the instructor taught is a semantic judgement,
so the models make it, with the one definition both prompts share (taught.py); the code only carries the result.

1. recall.check_recall names the taught words that no card accounts for.
2. One call writes the entries for exactly those words, under the extraction prompt's own rules for a word entry.
   The model may leave a listed term out when the transcript shows it is not a taught word: a second opinion on the
   reviewer, so a false alarm does not become a card.
3. The new cards are placed where the lesson teaches them. Nothing existing is edited, reordered or removed.

It is fail-open and bounded: if a step cannot finish (no model of the WHOLE chain answered within DEADLINE_SECONDS), the run goes
on with the cards it already has, the log says what is missing, and the report carries `error` -- the pipeline then marks the
lesson incomplete and the listener retries it later (incomplete.py). It never blocks, and it only ever adds. Its model calls go
through gateway.call_chain like every other stage; it has no retry loop of its own."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import List

from google.genai import types
from pydantic import BaseModel

from . import audit, recall
from .extractor import _get_models
from .gateway import call_chain, make_client, max_settings
from .languages import SCRIPT_RE
from .models import REQUEST_TIMEOUT_MS
from .single_extract import SYSTEM, Word, to_outcome
from .termkey import covered_by, terms_match

DEADLINE_SECONDS = REQUEST_TIMEOUT_MS // 1000 + 60       # how long an outage is waited out before the pass is skipped

COMPLETION_ADDENDUM = """

THIS IS A COMPLETION CALL, NOT A FULL EXTRACTION. A first pass already wrote this lesson's cards and missed the words listed under TERMS TO ADD, which a reviewer found taught in the transcript. Write the `words` entries for exactly those terms, by every rule above for a word entry (meaning, note, examples); the listed line shows where he teaches each one. Write no other entry. If, after reading the transcript, a listed term is not a word he taught by the definition above, leave it out: an empty list is a valid answer. When a STORY section is given, it is the story already written for this lesson: an example that is a story sentence is copied exactly as it stands there."""


class Completion(BaseModel):
    words: List[Word]


@dataclass
class CompletionReport:
    missing: list[str] = field(default_factory=list)   # taught words the reviewer found without a card
    added: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)  # listed, but not turned into a card (see complete_outcome)
    error: str | None = None


def _teach_pos(lines: list[str], term: str) -> int:
    """Index of the first transcript line that names the term AND is his Arabic (the story text at the top and the
    English sentences he reads are not where he teaches a word); -1 when there is none."""
    variants = [v.strip().lower() for v in re.split(r"\s*/\s*", term or "") if v.strip()]
    if not variants:
        return -1
    for i, ln in enumerate(lines):
        low = ln.lower()
        if (not SCRIPT_RE or SCRIPT_RE.search(ln)) and any(v in low for v in variants):
            return i
    return -1


def _insert(items: list, new, lines: list[str], hint_line: str = "") -> None:
    """Put a new word card where the lesson teaches it: before the first existing word taught later, else after the
    last word card. Existing items keep their order."""
    pos = _teach_pos(lines, new.term)
    if pos < 0 and hint_line:
        pos = next((i for i, ln in enumerate(lines) if ln.strip() == hint_line.strip()), -1)
    words = [i for i, it in enumerate(items) if getattr(it, "category", "") == "vocabulary"]
    at = (words[-1] + 1) if words else len(items)
    if pos >= 0:
        for i in words:
            if _teach_pos(lines, items[i].term) > pos:
                at = i
                break
    items.insert(at, new)


def _ask(client, models: list[str], system: str, text: str, log):
    """One completion call over the whole chain, through the gateway. Raises when no model answered within DEADLINE_SECONDS."""
    def attempt(model: str):
        t0 = time.time()
        audit.event("attempt_start", stage="completion", model=model)
        try:
            r = client.models.generate_content(model=model, contents=text, config=types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json", response_schema=Completion,
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS), **max_settings()))
            out = r.parsed if r.parsed is not None else Completion.model_validate(json.loads(r.text))
        except Exception as e:  # noqa: BLE001 - recorded, then the gateway decides what the failure means
            audit.event("attempt_end", stage="completion", model=model, ok=False, seconds=round(time.time() - t0, 2), error=repr(e)[:500])
            raise
        audit.event("attempt_end", stage="completion", model=model, ok=True, seconds=round(time.time() - t0, 2))
        return out

    try:
        return call_chain(list(models), attempt, log, "completion", deadline_seconds=DEADLINE_SECONDS)
    except Exception as e:
        audit.save("completion_FAILED", {"error": repr(e)[:500]})
        raise


def complete_outcome(course, outcome, transcript_text: str, log=print, models=None) -> CompletionReport:
    """Add the cards for taught words that extraction missed (see the module docstring). Never raises."""
    rep = CompletionReport()
    try:
        lines = [x for x in (transcript_text or "").split("\n") if x.strip()]
        recall_rep = recall.check_recall(transcript_text, outcome.items, course=course, log=log, models=models)
        if recall_rep.error:
            log(recall_rep.summary())            # the check could not run: nothing to complete, the post-push check retries
            rep.error = recall_rep.error
            audit.event("completion_skipped", reason="the recall check could not run", error=rep.error)
            return rep
        outcome.recall_done = True               # the review of the extraction ran: it is not repeated after the push
        log(recall_rep.summary())
        if not recall_rep.missed:
            audit.event("completion_skipped", reason="the recall check found no taught word without a card")
            return rep
        rep.missing = [t for t, _r in recall_rep.missed]
        listed = "\n".join(f'- {t} | line: "{recall_rep.lines.get(t, "")}" | reason: {r}' for t, r in recall_rep.missed)
        story = (getattr(outcome, "story_text", "") or "").strip()
        story_block = ("STORY (already written for this lesson; copy a story sentence as it stands here):\n" + story + "\n\n") if story else ""
        text = "TERMS TO ADD:\n" + listed + "\n\n" + story_block + "TRANSCRIPT:\n" + "\n".join(lines)
        use = list(models if models is not None else _get_models(course))
        client = make_client()
        try:
            schema_json = Completion.model_json_schema()
        except Exception:  # noqa: BLE001
            schema_json = str(Completion)
        system = SYSTEM + COMPLETION_ADDENDUM
        audit.save("completion_request", {"label": "completion", "models_in_order": use, "timeout_ms": REQUEST_TIMEOUT_MS,
                                          "input_chars": len(text), "system_prompt": system, "schema": schema_json,
                                          "input_text": text})
        try:
            model, res = _ask(client, use, system, text, log)
        except Exception as e:  # noqa: BLE001 - fail-open: the run goes on with the cards it has
            rep.error = str(e)[:300]
            audit.event("completion_skipped", reason="no model answered", error=rep.error, missing=rep.missing)
            log(f"  Completion pass skipped (nothing was changed; the words above have no card): {rep.error}")
            return rep
        audit.save("completion_response", {"stage": "completion", "model_used": model, "parsed": res})
        known = recall._terms(outcome.items)
        new_items = to_outcome(model, {"words": [w.model_dump() for w in res.words], "differences": [], "idiom": None,
                                       "story": [], "rules": [], "story_title": ""}).items
        added, ignored = [], []
        for it in new_items:
            t = it.term.strip()
            hit = next((k for k in known if covered_by(t, k)), None) if t else None
            if not t or not it.meaning.strip() or hit is not None:
                ignored.append({"term": t, "why": "a card already accounts for it" if hit is not None else "no term or no meaning", "card": hit})
                continue                          # nothing to carry, or a card already accounts for it
            hint = recall_rep.lines.get(next((m for m in rep.missing if terms_match(m, t)), ""), "")
            _insert(outcome.items, it, lines, hint)
            known.append(t)
            added.append(it)
        rep.added = [it.term for it in added]
        rep.left_out = [m for m in rep.missing if not any(terms_match(m, a) for a in rep.added)]
        audit.save("completion_added_items", added)
        audit.event("completion_done", missing=len(rep.missing), added=len(rep.added), left_out=len(rep.left_out), model_used=model,
                    missing_terms=rep.missing, added_terms=rep.added, left_out_terms=rep.left_out, ignored=ignored)
        if rep.added:
            log(f"  Completion pass: added {len(rep.added)} card(s): {rep.added}")
        if rep.left_out:
            log(f"  Completion pass: {len(rep.left_out)} listed term(s) got no card (the model judged them not taught, "
                f"or a card already covers them): {rep.left_out}")
        return rep
    except Exception as e:  # noqa: BLE001 - an optional pass never stops the run
        rep.error = repr(e)[:300]
        audit.event("completion_skipped", reason="the pass errored", error=rep.error)
        log(f"  Completion pass errored, continuing without it: {rep.error}")
        return rep
