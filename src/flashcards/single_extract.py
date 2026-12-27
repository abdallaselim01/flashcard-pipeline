"""Single-call extraction: ONE prompt over the whole lesson transcript -> the ExtractionOutcome the card formatter reads.

The model decides everything semantic (where the story is, which words are taught, what the notes say, what the rules are, what each
rule and each comparison body says). The code only (1) sends the request, (2) copies the answer's fields into VocabItem / RuleItem
(a body is the paragraphs the model wrote; a paragraph that starts with the example mark is one of his English example sentences,
and the sentences that get audio are read from those paragraphs only -- the code never guesses), and (3) records the request,
every attempt and the raw answer in the run's audit trail. It never deletes, rewrites or re-checks a card."""
from __future__ import annotations

import json
import time
from typing import List, Optional

from google.genai import types
from pydantic import BaseModel, Field

from .languages import localize
from .taught import COMPARISON_HEAD, COMPARISON_TAIL, NOT_ENTRY_FUNCTION, STORY_ATTENTION
from . import audit
from .extractor import ComparePart, ExtractionOutcome, RuleItem, TeacherExample, VocabItem, _get_models, call_chain
from .gateway import make_client, max_settings

from .models import REQUEST_TIMEOUT_MS  # the one timeout every model call uses (models.py)


class Ex(BaseModel):
    sentence: str = Field(description=localize("One complete {target} sentence, from its first word to its final punctuation, never a piece that starts or ends in the middle of a sentence."))
class Word(BaseModel):
    term: str
    meaning: str = Field(description="Every meaning he gives for this term itself, in his own words and order, separated by ' / ' when there is more than one. What a part of the term means on its own is not a meaning of the term.")
    note: str = Field(description="Only what he says about the word that the meaning does not already say, in his own words (his dialect, never reworded); never the meaning again, in his words or in others. Empty if he adds nothing.")
    examples: List[Ex]
class Block(BaseModel):
    word: str = Field(description="The compared word this block explains, exactly as he says it. Empty for what he says about the comparison as a whole.")
    paragraphs: List[str] = Field(description=localize("What he says about this word, in his order: one paragraph per point, in his own terms and his <<{dialect} ||>>colloquial wording. An {target} example sentence he gives is its own paragraph that starts with the example mark."))
class Diff(BaseModel):
    words: List[str]
    blocks: List[Block] = Field(description="The body in his order: one block per compared word, and a block with an empty word for what he says about the comparison as a whole, at the place where he says it.")
class Idiom(BaseModel):
    term: str
    meaning: str = Field(description="Every meaning he gives for the idiom, in his own words and order, separated by ' / ' when there is more than one.")
    note: str = Field(description="How the idiom came about and anything else he adds beyond the meaning, in his own words (his dialect, never reworded); never the meaning again, in his words or in others. Empty if he adds nothing.")
    examples: List[Ex]
class Rule(BaseModel):
    parent_rule: str
    sub_topic: str
    paragraphs: List[str] = Field(description=localize("The body in his order: one paragraph per point he makes, in his own terms and his <<{dialect} ||>>colloquial wording. An {target} example sentence he gives is its own paragraph that starts with the example mark."))
class Lesson(BaseModel):
    story: List[str]
    story_title: str = Field(description=localize("A short {target} title for the story (two to six words) that says what the story is about, taken only from the story's own content. A title or heading that is part of the passage itself is used as it is; a name he announces before he starts reading is not used. Never the name of the lesson, the course or a grammar rule."))
    words: List[Word]
    differences: List[Diff]
    idiom: Optional[Idiom]
    rules: List[Rule]

SYSTEM = localize("""This is the transcript of one lesson from an {target}-vocabulary course. The instructor speaks {spoken} and teaches {target}. A lesson runs in this order: Vocabulary, Story, Deep Dive (grammar), Fine Line (differences between similar words, ending with an idiom), then Bear With Me (practice; ignore it).

Extract the following, listing the items of each part in the order he teaches them.

1. story: the story text itself, as a list of paragraphs, starting with the first line of the passage he reads and containing nothing else. Whatever he says to introduce it before he starts reading, including its name or title even when he says it aloud in {target}, is not part of the story. Punctuate and paragraph it by the standard rules of {target} writing, never by his pauses or the way he chunks it for translation: spoken words in quotation marks with the closing punctuation inside them, a new paragraph when the topic changes (a new scene, day or place) or when a different character speaks, and never one sentence split across two paragraphs. A title or heading that is part of the passage he reads is a paragraph of its own, with no punctuation added. story_title: a short {target} title for the story (two to six words) that says what the story is about, taken only from the story's own content; when a title or heading is part of the passage itself, use it; a name he announces before he starts reading is not part of the passage and is not used. It is never the name of the lesson, the course or a grammar rule.

2. words: every word or expression he teaches in Vocabulary, and every one he gives special attention to in the Story (one entry each, even if he returns to it). In the Story, special attention means going beyond the {explain} equivalent he gives while translating the sentence: he """) + STORY_ATTENTION + """. """ + NOT_ENTRY_FUNCTION + """ When he explains two close expressions together, they are ONE entry whose term lists both, joined with " / ". """ + COMPARISON_HEAD + """ (see differences) """ + COMPARISON_TAIL + localize(""" The name of a category he announces for the words that follow, and the words he explains only to translate that name, are not entries; the entries are the words he lists under it. Each entry has a term and:
- meaning: every meaning he gives for the term, in his own words and in his own order; when there is more than one, separate them with " / ". Apart from restoring a misheard word as described below, the only change you make to his wording is the form: when the term is the base (dictionary) form, give each {explain} meaning in the matching base form (for a verb, the simple present; for any other kind of word, exactly the form he gave), even if he said it in the past tense for a sentence in the story.
- note: everything else he says about the word beyond its meaning, in his own words: what it names or is for, how it is formed, how it is used, how it is pronounced when he describes that in words, what he tells the learner to remember. A further meaning of the word is not a note (it belongs in meaning): an equivalent word or expression he gives is a meaning, never a note, and it is a meaning of the term itself, not of one of its parts (what a part of the term means on its own explains how the term is formed, which is a note). The note carries only what the meaning does not already say: when one of his sentences states the meaning and also explains something more, the note keeps the explanation, in his own words, and not the part that states the meaning (that part belongs to meaning and is never repeated in the note, in his words or in others); when the part that adds something cannot stand without the part that states the meaning, the note still keeps only the adding part, exactly as he said it, even if it reads as a fragment, and no word is added to complete it; what is removed is only the equivalent words that belong to the meaning, and everything else he adds (a condition, a contrast, a number, a remark) stays in the note; empty if he adds nothing. An explanation stays whole: when one of his sentences only makes sense together with the one before it, keep both, in his own words; never keep half of an explanation (the one part that is dropped is the part that states the meaning).
- examples: every {target} sentence that shows the word: first the story sentence containing it, if any, then the other sentences he gave for it. Every sentence is the whole sentence, from its first word to its final punctuation, as it stands in the story you wrote or as he said it; the transcript's lines are often only parts of sentences, so never copy a piece that starts or ends in the middle of one.

3. rules: each grammar rule in Deep Dive. parent_rule (its natural name), sub_topic (what this lesson covers of it) and paragraphs (see Card bodies below).

4. differences: each group of similar words he compares. words: the words compared; blocks (see Card bodies below). A comparison he gives as one passage, even in the middle of the Story, is one differences entry.

5. idiom: the idiom that ends Fine Line. term; meaning (as for words, in his own words); note (how the idiom came about (its origin), exactly as he tells it, and anything else he adds beyond the meaning, including the literal meaning of the idiom when he gives it; never add a literal translation he did not give); examples.

Card bodies (rules and differences). You write the body of each of these cards as a structured summary of what he taught. It follows the order and the flow of his explanation, uses his own terms and expressions (the exact words he uses for the rule, its parts, the conditions and the examples) in his own dialect and level of language, and it is complete: nothing he said is left out and nothing of yours is added. It is a summary, not a transcript: do not string his spoken sentences together one after another; say each point once, tightly, and leave out his fillers and repetitions (greetings, asking the learner to comment, remarks that only check whether the learner is following). Write it in his <<{dialect} ||>>colloquial wording and never turn his spoken words into written formal {explain} equivalents[[ (for example colloquial verb forms with a b- prefix into formal present-tense forms, or his colloquial words for this, which and that into formal ones)||]]. Complete means that the body holds every definition, every example together with what he says about it (its translation, why a word is repeated or left out, what the example shows), every list, number, condition, comparison, analogy, reason, warning and digression, his recap, and every question he asks the learner together with the options he offers and his answer (a question stays a question). A body covers everything he says from where he introduces that rule or comparison to where he finishes it, and nothing that belongs to another part of the lesson. Do not invent a structure or a template: each lesson and each rule is different, so the body has the shape of his own teaching (a wrong example appears only if he gives one; an example he promises but does not say is not invented).

The shape of a body: a rule's body is paragraphs, in his order, one string per point he makes. A differences card's body is blocks, in his order: one block per compared word, whose word is that word exactly as he says it and whose paragraphs are what he says about that word, including its examples; what he says about the comparison as a whole (before, between or after the words) goes in a block whose word is empty, at the place where he says it; what he says that relates the compared words to one another as a group (what they share, how they are connected, the principle that tells them apart) is part of that, and is never dropped because it fits none of the words. An {target} example sentence he gives to show how a word or a rule is used is its own paragraph: it starts with \u00bb followed by a space, then the sentence exactly as he said it, and nothing else; what he says about the example (its translation, why a word is repeated or left out, what it shows) goes in the paragraph after it. His {target} definition, a statement of a rule, a question or any other {target} text is not an example, so it does not start with \u00bb. Never start a paragraph with \u00bb except for an example sentence. When he names a part of his own explanation (a numbering word such as first or second, a case or type name, his recap marker), start that paragraph with his own label wrapped in ** ** (for example **label** followed by the rest of the paragraph); use ** ** for nothing else.

Rules for everything you write:
- Write every meaning, note and explanation in the instructor's own language, dialect, style and precision of wording: {explain} in his own <<{dialect} ||>>dialect if he explains in {explain}, {target} if he explains in {target}, a mix the way he mixes them. Build every sentence from his own words and expressions, never replacing them with other words (the only exceptions: the base form of a meaning, described under words, and a misheard word, described below) and never changing his level of language in either direction (colloquial into formal, or formal into colloquial). Condensing only ever means dropping repetition and filler, never rewording.
- In each word and idiom entry, add nothing he did not say and leave out nothing he said about it except what repeats its meaning (see note). Everywhere, adding includes a connecting word, a condition or a clarification of your own. Keep the situation he sets up for an example and what he says about how it may be used.
- Copy every {target} sentence exactly as he said it.
- The learner is still learning, so [[in Arabic put a diacritic ONLY on the single letter that decides the reading, and ONLY in a word that could be read in more than one way without it.||write {explain} in its ordinary standard spelling.]]
- The transcript was produced by speech recognition and may contain misheard words: when an {explain} word clearly does not fit the context, write the word the instructor actually said, judged from the context. Check every {explain} word in every field this way, whether it is a meaning, a note or an explanation, and correct any word that is not a real word in context.
- The transcript is text only. When he demonstrates how something sounds (a pronunciation, a stress, a way of saying it, two ways of saying the same word) and the text does not describe it in words, write nothing about the sound: never describe a sound that the text does not describe.
- A passage the transcript marks [unclear] could not be heard: never build an entry, an example or a word from it, and never guess what it said.
- Spell every {explain} word correctly.""")


def _usage(r):
    um = getattr(r, "usage_metadata", None)
    try:
        return um.model_dump(exclude_none=True) if um is not None else None
    except Exception:  # noqa: BLE001
        return str(um)


def _finish(r):
    try:
        return str(r.candidates[0].finish_reason)
    except Exception:  # noqa: BLE001
        return None


def _call(client, models, system, schema, text, log, label):
    """One model stage. The audit trail gets the request BEFORE the call (so a hung call still shows what was sent),
    every attempt as it starts and ends (model, seconds, cache hit, tokens, error), and the raw + parsed answer."""
    attempts: list[dict] = []
    try:
        schema_json = schema.model_json_schema()
    except Exception:  # noqa: BLE001
        schema_json = str(schema)
    audit.save(f"{label}_request", {"label": label, "models_in_order": list(models), "sampling": "temperature/top_p/top_k are ignored by Gemini 3.6+; thinking_level=xhigh (high after two cut-off answers), max_output_tokens=65536",
                                    "timeout_ms": REQUEST_TIMEOUT_MS, "input_chars": len(text),
                                    "system_prompt": system, "schema": schema_json, "input_text": text})

    def attempt(m):
        rec = {"model": m}
        t0 = time.time()
        audit.event("attempt_start", stage=label, model=m)
        try:
            r = client.models.generate_content(model=m, contents=text, config=types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json", response_schema=schema,
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS), **max_settings()))
            rec.update(from_cache=bool(getattr(r, "from_cache", False)), answered_by=getattr(r, "cached_from", None) or m, finish_reason=_finish(r), usage=_usage(r),
                       raw_text=getattr(r, "text", None))
            out = r.parsed if r.parsed is not None else schema.model_validate(json.loads(r.text))
            rec["ok"] = True
            return out
        except Exception as e:  # noqa: BLE001 - recorded, then handled by call_chain
            rec.update(ok=False, error=repr(e)[:2000])
            raise
        finally:
            rec["seconds"] = round(time.time() - t0, 2)
            attempts.append(rec)
            audit.event("attempt_end", stage=label, **{k: v for k, v in rec.items() if k != "raw_text"})

    try:
        model, res = call_chain(models, attempt, log, label)
    except Exception as e:
        audit.save(f"{label}_FAILED", {"error": repr(e), "attempts": attempts})
        raise
    audit.save(f"{label}_response", {"stage": label, "model_used": model, "attempts": attempts, "parsed": res})
    return model, res


_EX_MARK = "\u00bb"  # same marker as rule_sections.INLINE / anki._INLINE_EX


def unescape(s: str) -> str:
    """A structured-output string sometimes arrives escaped twice: a literal backslash + n where a line break was meant.
    Nothing this course writes ever contains a backslash, so at the one boundary where model text enters the code it
    is turned back into what it stood for."""
    return s.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", " ").replace('\\"', '"')


def _repair(o, hits: list):
    if isinstance(o, str):
        n = unescape(o)
        if n != o:
            hits.append(o[:40])
        return n
    if isinstance(o, list):
        return [_repair(x, hits) for x in o]
    if isinstance(o, dict):
        return {k: _repair(v, hits) for k, v in o.items()}
    return o


def _clean(paragraphs) -> list:
    return [p.strip() for p in paragraphs or [] if p and p.strip()]


def _examples(paragraphs) -> list[str]:
    """His example sentences: only the paragraphs the model marked as examples."""
    return [p[len(_EX_MARK):].strip() for p in paragraphs if p.startswith(_EX_MARK) and p[len(_EX_MARK):].strip()]


def _ex(items) -> list[TeacherExample]:
    return [TeacherExample(sentence=e["sentence"].strip()) for e in items if e["sentence"].strip()]


def to_outcome(model: str, d: dict) -> ExtractionOutcome:
    hits: list = []
    d = _repair(d, hits)
    if hits:
        audit.event("escape_repaired", stage="lesson", strings=len(hits), first=hits[0])
    items: list[VocabItem] = []
    for w in d["words"]:
        items.append(VocabItem(term=w["term"].strip(), meaning=w["meaning"].strip(), notes=w["note"].strip(),
                               category="vocabulary", teacher_examples=_ex(w["examples"])))
    for df in d["differences"]:
        words = [w.strip() for w in df["words"] if w.strip()]
        blocks = [(b["word"].strip(), _clean(b["paragraphs"])) for b in df["blocks"]]
        blocks = [(w, ps) for w, ps in blocks if ps]
        paras = [p for _w, ps in blocks for p in ps]
        items.append(VocabItem(term=" vs. ".join(words), meaning="", category="differences", body="\n\n".join(paras),
                               compare=[ComparePart(term=w, definition="\n\n".join(ps), gloss="") for w, ps in blocks],
                               teacher_examples=[TeacherExample(sentence=s) for s in _examples(paras)]))
    idm = d.get("idiom")
    if idm:
        items.append(VocabItem(term=idm["term"].strip(), meaning=idm["meaning"].strip(), notes=idm["note"].strip(), category="vocabulary",
                               teacher_examples=_ex(idm["examples"])))
    rules = []
    for r in d["rules"]:
        paras = _clean(r["paragraphs"])
        rules.append(RuleItem(parent_rule=r["parent_rule"].strip(), sub_topic=r["sub_topic"].strip(),
                              explanation="\n\n".join(paras), examples=_examples(paras)))
    story = "\n\n".join(x.strip() for x in d["story"] if x.strip())
    return ExtractionOutcome(items=items, model_used=model, story_text=story, rules=rules, story_title=(d.get("story_title") or "").strip())


def extract_single(course, lesson_title: str, transcript_text: str, log=print) -> ExtractionOutcome:
    if not transcript_text or not transcript_text.strip():
        raise ValueError("extract_single needs the lesson transcript text")
    lines = [x for x in transcript_text.split("\n") if x.strip()]
    client = make_client()
    models = _get_models(course)
    log(f"  Single-call extraction: {len(lines)} lines")
    model_used, res = _call(client, models, SYSTEM, Lesson, "\n".join(lines), log, "lesson")
    outcome = to_outcome(model_used, res.model_dump())
    log(f"  Extracted: {len(outcome.items)} cards, {len(outcome.rules)} rule topics, story {len(outcome.story_text)} chars")
    audit.event("extraction_done", cards=len(outcome.items), rules=len(outcome.rules), model_used=model_used)
    audit.save("final_items_before_anki", outcome.items)
    audit.save("final_rules_before_anki", outcome.rules)
    return outcome
