"""
Merges one lesson's grammar-rule contribution (a RuleItem, extracted
alongside the normal vocab/story extraction -- see courses/example_course.py
and extractor.py's `rules` field) into that rule's single, cumulative Anki
card, instead of creating a new card every time.

Why this needs its own separate Gemini call: deciding "does this new
content belong to an existing card, and if so what should the merged
result look like" requires seeing the CURRENT content of every existing
rule card, which isn't known until after the main lesson extraction and an
Anki lookup -- it can't happen in the same call that reads the transcript.
"""
from __future__ import annotations

import time

from .languages import localize
from .gateway import make_client, max_settings
from .models import REQUEST_TIMEOUT_MS, active_key

from dataclasses import dataclass

from google.genai import types
from pydantic import BaseModel

from .extractor import RuleItem

MERGE_SYSTEM_PROMPT = localize("""\
You maintain a small set of cumulative grammar-rule reference cards for an \
{target} course. Each card covers ONE parent grammar rule (e.g. "Simple Past \
Tense") and accumulates everything taught about it across many lessons over \
time -- a lesson often teaches only one part of a larger rule.

You will be given:
1. A list of EXISTING rule cards (title + current sections), possibly empty. \
   Every section is labelled with where it came from: [THIS lesson] = it was \
   already contributed by the very lesson you are merging now, [earlier lesson], \
   or [unknown lesson].
2. NEW content just extracted from today's lesson: a parent rule name, a \
   sub-topic, an explanation, and example sentences.

Decide:
- Does the new content belong to one of the EXISTING cards (the same \
overall grammar rule, even if named slightly differently -- e.g. "Simple \
Past" and "Past Simple Tense" are the same rule)? If yes, `is_new_rule` \
is false and `matched_card_index` is that card's [N] index shown below.
- If it's a genuinely different rule not covered by any existing card, \
`is_new_rule` is true, `matched_card_index` is -1, and `rule_title` is a \
clean, natural title for it (reuse the parent rule name from the new \
content unless it needs cleaning up).
- If it belongs to an existing card, `rule_title` is that card's title exactly as shown, never a new name.

Then decide `add_section`: whether the new content becomes a NEW section of \
the matched card. You do not write any section text -- the code copies the \
new content onto the card exactly as it was extracted and never alters the \
existing sections. Rules:
- Set `add_section` to false if the new content covers the same sub-topic or \
the same example sentences as a section labelled [THIS lesson]: this lesson \
is being processed again, and the same lesson must never appear twice on a card.
- Set it to false if the new content is genuinely just restating a sub-topic \
already covered by an [earlier lesson] section.
- Otherwise set it to true: the card only grows, and only with a genuinely \
NEW sub-topic. For a new card (`is_new_rule` true) it is true.
""")


class RuleSection(BaseModel):
    title: str
    explanation: str
    examples: list[str] = []


class RuleMergeDecision(BaseModel):
    is_new_rule: bool
    matched_card_index: int  # index into the numbered EXISTING RULE CARDS list, or -1 if is_new_rule
    rule_title: str
    add_section: bool = True  # False: this lesson's content is already on the matched card (replay) or only restates an earlier lesson's sub-topic


@dataclass
class ExistingRuleCard:
    note_id: int
    title: str
    plain_content: str


def merge_rule_update(
    existing_cards: list[ExistingRuleCard],
    new_rule: RuleItem,
    gemini_models: tuple[str, ...] = (),
    log=print,
) -> RuleMergeDecision:
    if not existing_cards:
        # Nothing to match against and nothing to merge: the only judgment left was a cleaner title, and the extracted
        # parent rule name already is the title. No model call, so no model-written text and no wait on a busy API.
        return RuleMergeDecision(is_new_rule=True, matched_card_index=-1,
                                 rule_title=(new_rule.parent_rule or new_rule.sub_topic or "").strip(), add_section=True)

    api_key = active_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")

    client = make_client()

    existing_block = "\n\n".join(
        f"[{i}] {c.title}\n{c.plain_content}" for i, c in enumerate(existing_cards)
    ) or "(no existing rule cards yet)"

    from . import rule_sections as _rs_new
    if _rs_new.inline_examples(new_rule.explanation):
        examples_block = localize("(his own {target} sentences are inside the explanation, as paragraphs, in the order he gave them)")
    else:
        examples_block = "\n".join(f"- {e}" for e in new_rule.examples) or "(none given)"

    user_content = f"""\
EXISTING RULE CARDS:
{existing_block}

NEW CONTENT FROM TODAY'S LESSON:
parent_rule: {new_rule.parent_rule}
sub_topic: {new_rule.sub_topic}
explanation: {new_rule.explanation}
examples:
{examples_block}
"""

    # Reuse the same course-agnostic model fallback list the main extractor
    # uses -- this is a small, cheap classification+merge call, not worth a
    # separate quota-tracking scheme.
    from .models import get_chain

    models = get_chain(gemini_models)  # single source of truth: models.py

    from . import audit
    audit.save("rule-merge_request", {"models": list(models), "system_prompt": MERGE_SYSTEM_PROMPT, "input_text": user_content})

    def attempt(model_name):
        # Every attempt is recorded start to end (model, seconds, outcome, error), like the extraction stage, and labelled
        # with the rule it serves, so the time of this stage can be split per call and per failure.
        rec = {"model": model_name.strip(), "rule": (new_rule.sub_topic or new_rule.parent_rule or "")[:60]}
        t0 = time.time()
        audit.event("attempt_start", stage="rule-merge", **rec)
        try:
            response = client.models.generate_content(
                model=model_name.strip(),
                contents=user_content,
                config=types.GenerateContentConfig(
                    system_instruction=MERGE_SYSTEM_PROMPT,
                    response_mime_type="application/json",
                    response_schema=RuleMergeDecision,
                    **max_settings(),
                    http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
                ),
            )
            if response.parsed is None:
                raise ValueError("unparsable rule-merge response")
            rec["ok"] = True
            return response.parsed
        except Exception as e:  # noqa: BLE001 - recorded, then handled by call_chain exactly as before
            rec.update(ok=False, error=repr(e)[:2000])
            raise
        finally:
            rec["seconds"] = round(time.time() - t0, 2)
            audit.event("attempt_end", stage="rule-merge", **rec)

    from .extractor import call_chain  # local import: extractor imports this package's modules

    _m, _res = call_chain(models, attempt, log, "rule-merge")
    audit.save("rule-merge_response", {"model_used": _m, "from_cache": None, "decision": _res})
    return _res
