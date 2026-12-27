"""
AI proofreading pass for card text (Arabic orthography, verb form, English term spelling),
guarded by code so it can only make those specific kinds of edits.

Why an LLM: correct taa marbuta/haa, alef maqsura/yaa, hamzat al-qat' vs al-wasl, and choosing
the right verb form need language understanding; code alone is blind to them. The code only
VERIFIES (grounding.py guards): orthography edits are proven by normalize() equality, verb-form
edits are limited to tiny per-word changes, term edits to spacing/hyphens. Anything outside
that is rejected and the original text is kept.
"""
from __future__ import annotations
from . import settings

from .languages import localize
from .gateway import make_client, max_settings
from .models import REQUEST_TIMEOUT_MS, active_key

import json

from google.genai import types
from pydantic import BaseModel

from .grounding import inflection_ok, orthography_only, term_respelling_only

BATCH_SIZE = settings.get("proofread.batch_size")

SYSTEM_PROMPT = localize("""\
[[You are a meticulous Arabic proofreader and lexicographer reviewing flashcards for an Arabic
speaker learning a foreign language. Each card has a foreign-language `term`, an Arabic `meaning`,
an optional Arabic `notes`, or (for "differences" cards) `compare` parts, each with a `term` and an
Arabic `definition`.

Fix ONLY these classes of problems. Everything else must stay EXACTLY as given.

1. ARABIC ORTHOGRAPHY (in `meaning`, `notes`, compare `definition`) must be flawless. Auto captions
   systematically lose these distinctions; restore them:
   - taa marbuta vs haa: write \u0628\u0637\u0631\u064a\u0642\u0629 \u062f\u0631\u0627\u0645\u064a\u0629, never \u0628\u0637\u0631\u064a\u0642\u0647 \u062f\u0631\u0627\u0645\u064a\u0647
   - taa marbuta (\u0629) vs the OPEN taa (\u062a) -- these are grammatically different, not a
     pronunciation variant like \u0629/\u0647 above: \u0629 ends a singular feminine noun/adjective
     (\u0645\u062f\u0631\u0633\u0629, \u0637\u0627\u0644\u0628\u0629), while \u062a ends a feminine plural or a past-tense verb
     (\u0645\u0639\u0644\u0645\u0627\u062a not \u0645\u0639\u0644\u0645\u0627\u0629, \u0642\u0627\u0644\u062a not \u0642\u0627\u0644\u0629). Fix it based on which of these two the
     word actually is, never by pattern-matching the ending alone.
   - alef maqsura vs yaa: \u0645\u0642\u0647\u0649, \u0625\u0644\u0649, \u0639\u0644\u0649 versus \u0641\u064a, \u0627\u0644\u0630\u064a
   - hamzat al-qat' vs al-wasl: \u0623 \u0625 \u0622 \u0621 versus \u0627 (\u0623\u0643\u062b\u0631, \u0625\u0642\u0627\u0645\u0629, \u0627\u0633\u062a\u0642\u0628\u0627\u0644, \u0627\u0644\u0627\u0633\u062a\u0639\u0644\u0627\u0645\u0627\u062a)
   - hamza on waw/yaa and the definite article.
   - a code-switched {target}/foreign word the instructor said mid-sentence (e.g. he says
     the {target} word "scream" while speaking Arabic) must stay in its OWN script (Latin
     letters), never transliterated into Arabic letters (\u0633\u0643\u0631\u064a\u0645 is wrong;
     write scream). This matches how other cards already embed Latin words inside Arabic text.
   - PUNCTUATION must be correct and in its proper place, not just present somewhere:
     use \u060c (Arabic comma) between clauses/items in a list, \u061f only for an actual
     question, \u061b before an explanation, and a final . or ! where the text is written
     as a full sentence. A single word or a short word-for-word translation gloss ("\u0645\u0642\u0647\u0649",
     "\u0634\u0642\u0629") is NOT a sentence and must NOT get a trailing period added -- only add
     end punctuation when the meaning is itself phrased as a sentence or explanation.
     Never leave punctuation misplaced mid-clause, and never add any that was not called for.
   - sound-alike letter confusions from dictation: \u062a/\u0637, \u062a/\u062b, \u0633/\u0635, \u062f/\u0636, \u0630/\u0638 -- fix these ONLY when it is the same word misspelled (e.g. the fridge word is \u062b\u0644\u0627\u062c\u0629, not \u062a\u0644\u0627\u062c\u0629), never when the two spellings are both real, different words (e.g. \u062f\u0631\u0628 "path/trained" and \u0636\u0631\u0628 "hit" are different words -- do not swap between them).
   - ASR damage to a whole word: the captions are machine-made and often drop long vowels (ا و ي) or
     merge/swap letters, so a real Arabic<</{dialect}||>> word comes out as a non-word or a different-looking one
     (جروف instead of جاروف "shovel", فاس instead of فأس). Restore the word the instructor actually
     said as the standard spelling of that SAME word, using <<{dialect}-{explain} knowledge||knowledge of {explain}>> and the {target} term
     being taught as context -- only when you are confident it is one word re-spelled.
   Do NOT change, add, remove, or reorder any WORD. Keep the dialect exactly as written (<<{dialect}||colloquial>>
   words such as \u0628\u064a\u0633\u0627\u0639\u062f, \u0627\u0644\u0644\u064a stay). Only the spelling of the same words changes.

2. STANDARD FORM: a verb `term` must always be given as its bare/base dictionary form
   ("declare", "hold", "fill", "dip", "share", "introduce") -- NEVER a conjugated/inflected
   form ("declared", "held") even if that is the exact form used in a story sentence. If a
   story-derived term is given to you already inflected, your job is to normalize `term`
   itself to the base form; the `example` sentence is untouched and keeps showing the real
   inflected usage from the story -- only `term` and `meaning` are normalized to match it.
   `meaning` for a verb term is then ALWAYS present tense, 3rd person masculine singular
   (\u064a\u0633\u0643\u0628, \u064a\u0645\u0633\u0643, \u064a\u0645\u0644\u0623), never past tense, imperative, or masdar.
   For a reciprocal action originally given in a mutual/plural form (\u062a\u0634\u0627\u0631\u0643\u0648\u0627, "they
   shared"), normalize `term` to the base verb ("share") and `meaning` to its Form-VI
   present (\u064a\u062a\u0634\u0627\u0631\u0643) if that reciprocal sense is what was actually meant.
   - noun: singular noun (plural only if the term is plural); adjective/adverb: the matching
     masculine-singular or adverbial form -- these are NOT verbs, so this rule does not apply
     to a participial adjective like "damaged" or "furnished", which stays as given.
     Apply the same to every synonym in a "/" list.
   Only change the inflection of words already present; never swap in a different word.

   The same standard-form rule covers EXPRESSIONS, idioms, phrasal verbs and collocations, not
   only single verbs: a `term` that starts with a verb starts with the BASE verb ("cry with joy",
   NOT "cried with joy"; "act as", NOT "acting as"; "expire", NOT "expires"; "burn the midnight
   oil", NOT "burning the midnight oil") and generalizes possessives ("lose one's temper", NOT
   "lost his temper"). The Arabic `meaning` of such a term is then present tense, 3rd person
   masculine singular (يبكي من الفرح, not بكى من الفرح). A participial adjective that is itself the taught word
   ("damaged", "booked", "stuck") stays as given.

   NUMBER: a noun `term` is singular (spice, coin) and its Arabic `meaning` is the matching
   SINGULAR noun (تابل, not توابل), unless the {target} noun is plural-only/normally plural (jeans, scissors,
   earrings, boots, gloves, noodles, fries, cosmetics) or uncountable. In a "differences" card,
   `gloss` is the plain Arabic equivalent of that single word (singular noun / present-tense verb)
   and `definition` explains the contrast: fix only the spelling/number of these, never swap one for
   the other and never move text between them.

3. TERM SPELLING (`term`, and compare `term`s): fix wrong word-division so it is the standard
   spelling of the SAME term, e.g. the noun "markdown" (not "mark down"); AND, for a verb
   term, normalize it to base form per rule 2 above ("declared" -> "declare"). If already
   standard/base form, return it unchanged. Never replace a term with a different word.
   {term_rule}

Return every `idx` exactly once with all fields (`compare` empty for normal cards).
||You are a meticulous {explain} proofreader and lexicographer reviewing flashcards for a speaker of {explain} learning
{target}. Each card has a {target} `term`, an {explain} `meaning`, an optional {explain} `notes`, or (for "differences" cards)
`compare` parts, each with a `term` and an {explain} `definition`.

Fix ONLY these classes of problems. Everything else must stay EXACTLY as given.

1. {explain} SPELLING AND PUNCTUATION (in `meaning`, `notes`, compare `definition`): standard spelling and correct punctuation,
   without changing, adding, removing or reordering any word. Keep the dialect exactly as written. A {target} word the teacher
   said mid-sentence stays in {target} spelling.

2. STANDARD FORM: a verb `term` is given in its dictionary form, and its `meaning` is the matching {explain} form; a noun `term`
   is singular unless it is normally plural or uncountable. Only change the inflection of words already present.

3. TERM SPELLING (`term`, and compare `term`s): the standard spelling of the SAME term. Never replace it with a different word.
   {term_rule}

Return every `idx` exactly once with all fields (`compare` empty for normal cards).
]]""")


class PFPart(BaseModel):
    term: str
    definition: str = ""
    gloss: str = ""


class PFItem(BaseModel):
    idx: int
    term: str
    meaning: str = ""
    notes: str = ""
    compare: list[PFPart] = []


class PFBatch(BaseModel):
    items: list[PFItem]


from .extractor import call_chain  # noqa: E402


def _models() -> list[str]:
    from .models import get_chain

    return get_chain()  # single source of truth: models.py


def guard(old: dict, new: dict, fix_terms: bool) -> tuple[dict, list[str]]:
    """Returns (accepted_card, rejection_messages). A field is accepted only if it stays
    inside its allowed edit class; otherwise the original is kept."""
    out = {"term": old["term"], "meaning": old["meaning"], "notes": old["notes"],
           "compare": [dict(p) for p in old["compare"]]}
    rej: list[str] = []
    if fix_terms and new["term"] != old["term"]:
        if term_respelling_only(old["term"], new["term"]) or orthography_only(old["term"], new["term"]):
            out["term"] = new["term"]
        else:
            rej.append(f"term {old['term']!r} -> {new['term']!r}")
    if new["meaning"] != old["meaning"]:
        if orthography_only(old["meaning"], new["meaning"]) or inflection_ok(old["meaning"], new["meaning"]):
            out["meaning"] = new["meaning"]
        else:
            rej.append(f"meaning {old['meaning']!r} -> {new['meaning']!r}")
    if new["notes"] != old["notes"]:
        if orthography_only(old["notes"], new["notes"]):
            out["notes"] = new["notes"]
        else:
            rej.append("notes reworded")
    if len(new["compare"]) == len(old["compare"]):
        for i, (po, pn) in enumerate(zip(old["compare"], new["compare"])):
            if fix_terms and pn["term"] != po["term"]:
                if term_respelling_only(po["term"], pn["term"]):
                    out["compare"][i]["term"] = pn["term"]
                else:
                    rej.append(f"compare term {po['term']!r} -> {pn['term']!r}")
            if pn["definition"] != po["definition"]:
                if orthography_only(po["definition"], pn["definition"]):
                    out["compare"][i]["definition"] = pn["definition"]
                else:
                    rej.append(f"compare definition reworded ({po['term']})")
            if pn.get("gloss", "") != po.get("gloss", ""):
                if orthography_only(po.get("gloss", ""), pn.get("gloss", "")):
                    out["compare"][i]["gloss"] = pn.get("gloss", "")
                else:
                    rej.append(f"compare gloss reworded ({po['term']})")
    elif old["compare"]:
        rej.append("compare structure changed")
    return out, rej


def proofread_cards(cards: list[dict], fix_terms: bool, log=print) -> dict[int, dict]:
    """cards: [{"idx","term","meaning","notes","compare":[{"term","definition"}]}].
    Returns {idx: accepted_card}. Raises RuntimeError when every model fails for a batch (the pipeline retries it)."""
    api_key = active_key()
    if not api_key or not cards:
        return {}
    client = make_client()
    term_rule = ("Term fixes are ENABLED." if fix_terms else
                 "Term fixes are DISABLED for this course: return every `term` exactly as given.")
    system = SYSTEM_PROMPT.replace("{term_rule}", term_rule)
    results: dict[int, dict] = {}
    for start in range(0, len(cards), BATCH_SIZE):
        chunk = cards[start:start + BATCH_SIZE]
        payload = json.dumps(chunk, ensure_ascii=False)
        def attempt(model):
            resp = client.models.generate_content(
                model=model, contents=payload,
                config=types.GenerateContentConfig(
                    system_instruction=system, response_mime_type="application/json",
                    response_schema=PFBatch, temperature=0.1,
                    **max_settings(),
                    http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS)))
            if resp.parsed is None:
                raise ValueError("unparsable proofreading response")
            return {it.idx: it for it in resp.parsed.items}

        _, got = call_chain(_models(), attempt, log, "proofread")  # raises when every model fails
        for old in chunk:
            it = got.get(old["idx"])
            if it is None:
                continue
            new = {"term": it.term, "meaning": it.meaning, "notes": it.notes,
                   "compare": [{"term": p.term, "definition": p.definition, "gloss": p.gloss} for p in it.compare]}
            accepted, rej = guard(old, new, fix_terms)
            for msg in rej:
                log(f"    proofread: rejected edit ({msg})")
            results[old["idx"]] = accepted
    return results


def proofread_items(items, fix_terms: bool, log=print) -> int:
    """Proofreads freshly extracted VocabItems in place. Returns the number changed."""
    cards = [{"idx": i, "term": it.term, "meaning": it.meaning, "notes": it.notes,
              "compare": [{"term": p.term, "definition": p.definition, "gloss": p.gloss} for p in it.compare]}
             for i, it in enumerate(items)]
    res = proofread_cards(cards, fix_terms, log)
    changed = 0
    for i, it in enumerate(items):
        acc = res.get(i)
        if not acc:
            continue
        before = (it.term, it.meaning, it.notes, [(p.term, p.definition, p.gloss) for p in it.compare])
        if it.compare:
            for p_old, p_new in zip(it.compare, acc["compare"]):  # keep "A vs. B" front in sync
                if p_old.term != p_new["term"]:
                    it.term = it.term.replace(p_old.term, p_new["term"])
            for p, a in zip(it.compare, acc["compare"]):
                p.term, p.definition = a["term"], a["definition"]
                p.gloss = a.get("gloss", p.gloss)
        else:
            it.term = acc["term"]
        it.meaning, it.notes = acc["meaning"], acc["notes"]
        if before != (it.term, it.meaning, it.notes, [(p.term, p.definition, p.gloss) for p in it.compare]):
            changed += 1
    log(f"  Proofread: {changed} of {len(items)} item(s) corrected.")
    return changed