"""
Audit (and, with --apply, repair) the cards already in the English course deck against the
lesson transcripts, for the defect classes the extraction prompt now prevents at the source:

  1. `term` not in canonical form (inflected idiom/phrase: "cried with joy" -> "cry with joy"),
     with the Arabic `meaning` kept in step (present tense);
  2. noun number (term singular, Arabic meaning singular: spice -> "تابل", not "توابل");
  3. differences ("A vs. B") cards whose rows lack the plain Arabic gloss of each word;
  4. missing instructor examples (idioms and many words have none on the card).

Same rule texts as the extraction prompt (imported from courses/example_course.py), so the
backfill and future extractions can never drift apart. The model only PROPOSES; code decides:
  * a term change is accepted only if it is the same expression up to inflection/spacing
    (termkey.terms_match), a meaning change only if it is a same-shape grammatical edit,
  * a gloss must be short Arabic text, and the existing definition text is never touched,
  * an example is accepted only if its `source` is a real transcript excerpt and the sentence
    contains the term (grounding.ground_teacher_examples).
A card is re-rendered through anki._format_back (cardedit.py), and only if parsing it back and
re-rendering reproduces the stored HTML byte for byte.

Usage (Anki must be running -- it is auto-launched):
    python scripts/audit_cards.py                  # dry run: writes a report, changes nothing
    python scripts/audit_cards.py --apply          # backup, then apply the accepted changes
    python scripts/audit_cards.py --lesson <vid>   # one lesson only (video id)
Re-run it any time; already-correct cards come back unchanged.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import re
import os
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from flashcards.languages import localize
from flashcards.config import load_env  # noqa: E402

load_env()

from google import genai  # noqa: E402
from flashcards.gateway import max_settings  # noqa: E402
from flashcards.models import REQUEST_TIMEOUT_MS, active_key  # noqa: E402
from google.genai import types  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from flashcards import archive  # noqa: E402
from flashcards.anki import (  # noqa: E402
    _invoke, _store_audio, backup_collection, ensure_anki_running, sync,
)
from flashcards.cardedit import is_block_compare, parse_back, render, roundtrip_ok  # noqa: E402
from flashcards.courses.example_course import (  # noqa: E402
    CANONICAL_FORM_RULES, GLOSS_RULES, NUMBER_RULES, PROFILE, TEACHER_EXAMPLE_RULES,
)
from flashcards.extractor import TeacherExample, VocabItem, _call_with_retry, _get_models  # noqa: E402
from flashcards.grounding import (  # noqa: E402
    ground_teacher_examples, normalize, orthography_only, strip_gloss_echo,
)
from flashcards.termkey import plain_front, terms_match  # noqa: E402

DECK = f"{PROFILE.deck_name}::Vocabulary"
ARABIC = re.compile(r"[\u0600-\u06FF]")
REPORT_DIR = Path("data/audit_cards")

AUDIT_PROMPT = (
    localize("You are auditing flashcards that ALREADY exist, from one lesson of an {spoken} "
    "{target} course, against that lesson's transcript (auto-captions: the {target} is often "
    "garbled, the Arabic around it is reliable). The cards were made by an earlier, weaker "
    "prompt and may have the defects the rules below describe. For EVERY card idx return its "
    "corrected version.\n\n"
    "Change ONLY what the rules require. A card that already complies must come back exactly "
    "unchanged (identical strings). When you change `meaning`, change only the grammar (tense "
    "or number) of the same words -- never paraphrase and never replace it with a different "
    "meaning. For a differences card leave `meaning` as given, return `compare` with the same "
    "terms in the same order, each with its `gloss`, and do not return definitions.\n\n"
    "`teacher_examples` here means ONLY examples the instructor gave in the transcript that are "
    "NOT already on the card (`existing_examples` lists what is already there); an empty list "
    "is the normal answer when there is nothing new.\n\n")
    + CANONICAL_FORM_RULES + "\n" + NUMBER_RULES + "\n" + GLOSS_RULES + "\n" + TEACHER_EXAMPLE_RULES
)


class AuditComp(BaseModel):
    term: str
    gloss: str = ""


class AuditCard(BaseModel):
    idx: int
    term: str
    meaning: str = ""
    compare: list[AuditComp] = []
    teacher_examples: list[TeacherExample] = []


class AuditResult(BaseModel):
    cards: list[AuditCard]


def log(msg: str = "") -> None:
    print(msg, flush=True)


# --------------------------------------------------------------------------- loading
def load_cards() -> list[dict]:
    ids = _invoke("findNotes", query=f'deck:"{DECK}"')
    cards = []
    for n in _invoke("notesInfo", notes=ids):
        tags = n["tags"]
        if "rule" in tags or "story" in tags:
            continue
        term = plain_front(n["fields"]["Front"]["value"])
        category = "differences" if "differences" in tags else "vocabulary"
        back = n["fields"]["Back"]["value"]
        cards.append({
            "id": n["noteId"], "tags": tags, "term": term, "category": category, "back": back,
            "front": n["fields"]["Front"]["value"], "cards": n["cards"],
            "vid": next((t[4:] for t in tags if t.startswith("vid_")), ""),
            "block": is_block_compare(back),  # the teacher's-own-paragraphs layout: written by the extraction, not row-editable
            "roundtrip": is_block_compare(back) or roundtrip_ok(back, term, category),
        })
    return cards


# --------------------------------------------------------------------------- audit
def ask_model(client, models, transcript: str, payload: list[dict]) -> AuditResult | None:
    no_transcript = (
        "(no transcript available for these cards -- fix only term form and number; "
        "return an empty teacher_examples list and empty glosses)"
    )
    contents = f"Transcript:\n{transcript or no_transcript}\n\nCards:\n" + json.dumps(payload, ensure_ascii=False)
    for m in models:
        t0 = time.time()
        try:
            resp = _call_with_retry(
                lambda: client.models.generate_content(
                    model=m, contents=contents,
                    config=types.GenerateContentConfig(
                        system_instruction=AUDIT_PROMPT, response_mime_type="application/json",
                        response_schema=AuditResult, temperature=0.1,
                        **max_settings(),
                        http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS)),
                ), log=log)
            if resp.parsed is not None:
                log(f"    {m} answered in {time.time() - t0:.0f}s")
                return resp.parsed
        except Exception as e:  # noqa: BLE001 - fall through to the next model
            log(f"    {m} failed: {str(e)[:100]}")
    return None


def propose(card: dict, ac: AuditCard, transcript: str, taken: set[str]) -> tuple[dict | None, list[str]]:
    """Applies the guards. Returns (change or None, rejection messages). `taken` is every vocabulary term in the deck, lowercased:
    a term is never changed into one another card already has (that is the duplicate the push itself refuses to add)."""
    item, _, _ = parse_back(card["back"], card["term"], card["category"])
    rej: list[str] = []
    ch: dict = {}

    if card["category"] != "differences" and ac.term and ac.term != card["term"]:
        if not terms_match(card["term"], ac.term):
            rej.append(f"term {card['term']!r} -> {ac.term!r}")
        elif ac.term.strip().lower() != card["term"].strip().lower() and ac.term.strip().lower() in taken:
            rej.append(f"term {card['term']!r} -> {ac.term!r}: another card already has that term")
        else:
            ch["term"] = ac.term

    if card["category"] != "differences" and ac.meaning and ac.meaning != item.meaning:
        if orthography_only(item.meaning, ac.meaning):
            ch["meaning"] = ac.meaning
        else:
            rej.append(f"meaning {item.meaning!r} -> {ac.meaning!r}")

    if card["category"] == "differences" and item.compare and len(ac.compare) == len(item.compare):
        glosses = []
        for part, new in zip(item.compare, ac.compare):
            g = (new.gloss or "").strip()
            if part.gloss:
                glosses.append(part.gloss)
            elif g and ARABIC.search(g) and len(g) <= 40 and new.term.strip().lower() == part.term.strip().lower():
                glosses.append(g)
            else:
                glosses.append("")
                rej.append(f"gloss for {part.term!r}: {g!r}")
        if glosses != [p.gloss for p in item.compare]:
            ch["glosses"] = glosses

    if ac.teacher_examples and transcript:
        tmp = VocabItem(term=card["term"], meaning=item.meaning, example=item.example, category=card["category"],
                        compare=item.compare, teacher_examples=ac.teacher_examples)
        ground_teacher_examples([tmp], transcript)
        have = {normalize(item.example)} | {normalize(e.sentence) for e in item.teacher_examples}
        room = 3 - len(item.teacher_examples)
        new = [e for e in tmp.teacher_examples if normalize(e.sentence) not in have][:max(room, 0)]
        if new:
            ch["examples"] = [e.sentence for e in new]
    return (ch or None), rej


def audit_lesson(client, models, vid: str, cards: list[dict], transcript: str, taken: set[str]) -> list[dict]:
    payload = []
    for i, c in enumerate(cards):
        item, _, _ = parse_back(c["back"], c["term"], c["category"])
        payload.append({
            "idx": i, "category": c["category"], "term": c["term"], "meaning": item.meaning,
            "compare": [{"term": p.term, "gloss": p.gloss, "definition": p.definition} for p in item.compare],
            "story_example": item.example, "existing_examples": [e.sentence for e in item.teacher_examples],
            "notes": item.notes,
        })
    result = ask_model(client, models, transcript, payload)
    if result is None:
        log("    !! no model answered -- lesson skipped")
        return []
    by_idx = {a.idx: a for a in result.cards}
    changes = []
    for i, c in enumerate(cards):
        ac = by_idx.get(i)
        if ac is None:
            continue
        ch, rej = propose(c, ac, transcript, taken)
        for r in rej:
            log(f"    rejected: {r}")
        if ch:
            if not c["roundtrip"]:
                log(f"    !! {c['term']!r}: stored HTML does not round-trip -- left alone")
                continue
            if "term" in ch:  # so two cards of this run cannot both be renamed to the same term
                taken.discard(c["term"].strip().lower())
                taken.add(ch["term"].strip().lower())
            changes.append({"id": c["id"], "term": c["term"], "category": c["category"], **ch})
    return changes


def apply_change(ch: dict, seen: dict) -> None:
    n = _invoke("notesInfo", notes=[ch["id"]])[0]
    old_term = plain_front(n["fields"]["Front"]["value"])
    old_sound = re.search(r"\[sound:([^\]]+)\]", n["fields"]["Front"]["value"])
    item, ex_tag, t_tags = parse_back(n["fields"]["Back"]["value"], old_term, ch["category"])
    front = n["fields"]["Front"]["value"]
    new_term = ch.get("term", old_term)
    if new_term != old_term:
        sound = _store_audio(new_term, PROFILE.tts_voice, PROFILE.id, seen, log=log)
        front = f"{new_term} {sound}".strip() if sound else new_term
        item.term = new_term
    if "meaning" in ch:
        item.meaning = ch["meaning"]
    if "glosses" in ch:
        for part, g in zip(item.compare, ch["glosses"]):
            part.gloss = g
    if "definitions" in ch:
        for part, d in zip(item.compare, ch["definitions"]):
            part.definition = d
    for sentence in ch.get("examples", []):
        item.teacher_examples.append(TeacherExample(sentence=sentence))
        t_tags.append(_store_audio(sentence, PROFILE.tts_voice, PROFILE.id, seen, log=log))
    back = render(item, ex_tag, t_tags)
    _invoke("updateNoteFields", note={"id": ch["id"], "fields": {"Front": front, "Back": back}})
    if new_term != old_term and old_sound and old_sound.group(1) not in front:
        try:  # drop the old pronunciation file when nothing else uses it
            if not _invoke("findNotes", query=f'"{old_sound.group(1)}"'):
                _invoke("deleteMediaFile", filename=old_sound.group(1))
        except Exception:  # noqa: BLE001 - cosmetic cleanup only
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--lesson", help="video id of a single lesson")
    ap.add_argument("--fix-echo", action="store_true",
                    help="remove a definition's leading repeat of its own gloss (reads current cards only, no model)")
    ap.add_argument("--report", help="apply this (hand-reviewed) report instead of auditing again")
    args = ap.parse_args()

    ensure_anki_running(log=log)
    cards = load_cards()
    log(f"{len(cards)} vocabulary/differences notes in {DECK} "
        f"({sum(1 for c in cards if not c['roundtrip'])} do not round-trip, "
        f"{sum(1 for c in cards if c['block'])} block-layout differences cards left to the extraction).")
    cards = [c for c in cards if not c["block"]]

    if args.fix_echo:
        changes = []
        for c in cards:
            if c["category"] != "differences" or not c["roundtrip"]:
                continue
            item, _, _ = parse_back(c["back"], c["term"], c["category"])
            new_defs = [strip_gloss_echo(p.gloss, p.definition) if p.gloss else p.definition for p in item.compare]
            if new_defs != [p.definition for p in item.compare]:
                changes.append({"id": c["id"], "term": c["term"], "category": c["category"], "definitions": new_defs})
        log(f"{len(changes)} differences card(s) with a repeated gloss at the start of a definition.")
        for ch in changes[:60]:
            log(f"  [{ch['id']}] {ch['term']!r}: {[d[:40] for d in ch['definitions']]}")
        if args.apply and changes:
            backup_collection(reason="audit_fix_echo", log=log)
            seen: dict[str, str] = {}
            for ch in changes:
                apply_change(ch, seen)
            log(f"Applied {len(changes)} change(s).")
            sync()
        elif changes:
            log("(dry run -- re-run with --apply)")
        return

    taken = {c["term"].strip().lower() for c in cards if c["category"] != "differences"}
    by_vid: dict[str, list[dict]] = collections.defaultdict(list)
    for c in cards:
        by_vid[c["vid"]].append(c)
    if args.report:
        by_vid = {}  # reviewed report supplied: no model calls

    client = genai.Client(api_key=active_key())
    models = _get_models(PROFILE)
    all_changes: list[dict] = json.loads(Path(args.report).read_text(encoding="utf-8")) if args.report else []
    for vid, group in sorted(by_vid.items()):
        if args.lesson and vid != args.lesson:
            continue
        lesson = archive.get_lesson(PROFILE.id, vid) if vid else None
        transcript = (lesson.transcript_text or "") if lesson else ""
        log(f"\n== lesson {vid or '(untagged)'}: {len(group)} cards, transcript {len(transcript)} chars")
        for start in range(0, len(group), 40):  # keep each model call a reasonable size
            all_changes += audit_lesson(client, models, vid, group[start:start + 40], transcript, taken)
            time.sleep(1)

    if not args.report:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        report = REPORT_DIR / f"audit_{stamp}.json"
        report.write_text(json.dumps(all_changes, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"\n{len(all_changes)} card(s) with proposed changes -> {report}")
    for ch in all_changes:
        parts = []
        if "term" in ch:
            parts.append(f"term -> {ch['term']!r}")
        if "meaning" in ch:
            parts.append(f"meaning -> {ch['meaning']!r}")
        if "glosses" in ch:
            parts.append(f"glosses {ch['glosses']}")
        if "examples" in ch:
            parts.append(f"+{len(ch['examples'])} ex: {ch['examples']}")
        log(f"  [{ch['id']}] {ch['term']!r}: " + "; ".join(parts))

    if args.apply and all_changes:
        backup_collection(reason="audit_cards", log=log)
        seen: dict[str, str] = {}
        done = 0
        for ch in all_changes:
            try:
                apply_change(ch, seen)
                done += 1
            except Exception as e:  # noqa: BLE001 - one bad card must not stop the rest
                log(f"  !! could not update {ch['term']!r}: {e}")
        log(f"Applied {done}/{len(all_changes)} change(s).")
        sync()
    elif all_changes:
        log("(dry run -- re-run with --apply to write these changes)")


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("audit_cards", main, enabled="--apply" in _sys.argv))
