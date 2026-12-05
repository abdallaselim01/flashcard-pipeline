"""
Remove duplicate SECTIONS from the cumulative grammar-rule cards.

A rule card holds one section per sub-topic, each stamped with the lesson that contributed
it. Before rule_sections.py / the replay guards in anki.plan_rule_updates existed, a lesson
that was processed more than once (a replay, a re-run after a prompt fix) or that produced
overlapping rule items appended the same content again, so one card could show the same
explanation and the same teacher examples two or three times. This script cleans up what is
already there; the guards make sure it cannot happen again, and the daily health check
(scripts/deck_health_check.py) reports any recurrence.

What counts as a duplicate (rule_sections.duplicate_clusters): sections of the SAME lesson
whose example sentences overlap. Sections of different lessons are never touched -- the card
is cumulative on purpose.

Which copy survives: the one whose examples are best backed by the lesson transcript (works
when the transcript has the English sentences intact, e.g. an audio transcript), then the one
whose Arabic explanation is closest to what the teacher actually said (his wording, not a
textbook paraphrase), then the one that kept more of the teacher's sentences, then the one
with more examples, then the earliest. The surviving
section's HTML is left byte for byte as it is -- nothing is rewritten or re-translated, the
other copies are simply removed. Teacher examples that exist only in a removed copy are
moved into the surviving section (appended to its examples list), so nothing the teacher
said is lost; the explanation text is never touched.

Usage (Anki must be running -- it is auto-launched):
    python scripts/dedupe_rule_sections.py                # dry run: report + plan file, changes nothing
    python scripts/dedupe_rule_sections.py --apply        # backup, remove the duplicates, rebuild review pages
    python scripts/dedupe_rule_sections.py --plan <file>  # (with --apply) use a hand-edited plan instead
Re-run any time; a card without duplicates comes back unchanged.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from flashcards.config import load_env  # noqa: E402

load_env()

from flashcards import archive, rule_sections  # noqa: E402
from flashcards.anki import _invoke, backup_collection, ensure_anki_running, sync  # noqa: E402
from flashcards.courses import DEFAULT_COURSE_ID, get_course  # noqa: E402
from flashcards.grounding import contains_phrase, normalize  # noqa: E402

PLAN_DIR = Path("data/dedupe_rule_sections")
_ARABIC_WORD = re.compile(r"[\u0600-\u06FF]{3,}")


def log(msg: str = "") -> None:
    print(msg, flush=True)


def _grounded(examples, transcript_norm: str) -> tuple[int, int]:
    """(how many examples occur in the lesson transcript, total characters of those) -- a short
    sentence that is merely a fragment of the teacher's longer one is grounded too, so the
    characters break the tie in favour of the copy that kept more of what the teacher said."""
    if not transcript_norm:
        return 0, 0
    hits = [e for e in examples if contains_phrase(transcript_norm, normalize(e))]
    return len(hits), sum(len(e) for e in hits)


def _explanation_support(explanation: str, transcript_norm: str) -> float:
    """Share of the explanation's Arabic words that the teacher actually said in the lesson. The
    captions garble the English sentences, so examples cannot be matched against them, but the
    Arabic is transcribed well: a copy that sounds like the teacher (his colloquial wording)
    scores high, a textbook-style paraphrase (formal Arabic) scores low."""
    words = set(_ARABIC_WORD.findall(normalize(explanation)))
    if not words or not transcript_norm:
        return 0.0
    spoken = set(_ARABIC_WORD.findall(transcript_norm))
    return round(len(words & spoken) / len(words), 2)


def _carry_over(removed_refs, keeper_examples) -> list[str]:
    """Teacher examples that exist only in the copies being removed, so they can move to the kept
    copy. Variants of one sentence (different wording of the same example) collapse to the
    longest, i.e. the most complete one."""
    carried: list[str] = []
    for ref in removed_refs:
        for e in ref.examples:
            if any(rule_sections.sentences_match(e, k) for k in keeper_examples):
                continue
            for i, c in enumerate(carried):
                if rule_sections.sentences_match(e, c):
                    if len(e) > len(c):
                        carried[i] = e
                    break
            else:
                carried.append(e)
    return carried


def _plan_card(note: dict, transcripts: dict[str, str]) -> dict | None:
    """The dedupe decision for one rule card, or None when it has no duplicate sections."""
    back = note["fields"]["Back"]["value"]
    refs = rule_sections.parse_sections(back)
    clusters = rule_sections.duplicate_clusters(refs)
    if not clusters:
        return None
    out = []
    for cluster in clusters:
        vid = refs[cluster[0]].vid
        if vid not in transcripts:
            lesson = archive.get_lesson(note["_course_id"], vid)
            transcripts[vid] = normalize(lesson.transcript_text or "") if lesson else ""
        scored = []
        for i in cluster:
            g, chars = _grounded(refs[i].examples, transcripts[vid])
            support = _explanation_support(refs[i].explanation, transcripts[vid])
            scored.append({"index": i, "title": refs[i].title, "examples": len(refs[i].examples), "grounded": g,
                           "grounded_chars": chars, "teacher_voice": support,
                           "explanation": refs[i].explanation[:90].replace("\n", " ")})
        keep = max(scored, key=lambda s: (s["grounded"], s["teacher_voice"], s["grounded_chars"], s["examples"], -s["index"]))
        keeper_examples = refs[keep["index"]].examples
        carry = _carry_over([refs[s["index"]] for s in scored if s["index"] != keep["index"]], keeper_examples)
        out.append({"vid": vid, "sections": scored, "keep_title": keep["title"], "keep_index": keep["index"],
                    "carry_examples": carry})
    return {"note_id": note["noteId"], "front": note["fields"]["Front"]["value"], "clusters": out}


def _title_hints(note: dict) -> list[str]:
    """Informational only: same-lesson sections that are probably one sub-topic (near-identical
    titles, or a shared example sentence) but are not clear duplicates because their examples
    differ. Different example sentences are real teacher content, so nothing is removed
    automatically -- a human decides."""
    refs = rule_sections.parse_sections(note["fields"]["Back"]["value"])
    clustered = {i for c in rule_sections.duplicate_clusters(refs) for i in c}
    hints = []
    for i in range(len(refs)):
        for j in range(i + 1, len(refs)):
            if (refs[i].vid and refs[i].vid == refs[j].vid and not ({i, j} <= clustered)
                    and (rule_sections.title_similar(refs[i].title, refs[j].title)
                         or rule_sections.shares_an_example(refs[i].examples, refs[j].examples))):
                hints.append(f"{note['fields']['Front']['value']} (noteId {note['noteId']}): '{refs[i].title}' / '{refs[j].title}'")
    return hints


def _print_plan(plan: list[dict], lesson_no: dict[str, int]) -> None:
    for card in plan:
        log(f"\n== {card['front']}  (noteId {card['note_id']})")
        for c in card["clusters"]:
            log(f"   lesson {lesson_no.get(c['vid'], '?')}: {len(c['sections'])} copies of the same content")
            for s in c["sections"]:
                mark = "KEEP  " if s["index"] == c["keep_index"] else "remove"
                log(f"     [{mark}] #{s['index']}  examples={s['examples']} in-transcript={s['grounded']} teacher-voice={s['teacher_voice']:.2f}  | {s['title'][:56]}")
                log(f"              {s['explanation']}")
            for e in c.get("carry_examples", []):
                log(f"     + teacher example moved into the kept copy: {e}")


def _apply_card(note: dict, card_plan: dict) -> bool:
    """Remove the non-kept copies from one card (moving teacher examples that only they had into
    the kept copy). Verifies the result before writing."""
    from flashcards.anki import _isolate_ltr_runs, _isolate_rtl_runs

    back = note["fields"]["Back"]["value"]
    spans = rule_sections.split_section_spans(back)
    refs = rule_sections.parse_sections(back)
    drop: set[int] = set()
    carry: dict[int, list[str]] = {}
    for c in card_plan["clusters"]:
        group = [i for i, r in enumerate(refs) if r.vid == c["vid"] and r.title in {s["title"] for s in c["sections"]}]
        keepers = [i for i in group if refs[i].title == c["keep_title"]]
        if len(keepers) != 1 or len(group) != len(c["sections"]):
            log(f"   ! noteId {note['noteId']}: the card changed since the plan was made -- skipped.")
            return False
        drop |= set(group) - {keepers[0]}
        if c.get("carry_examples"):
            carry[keepers[0]] = list(c["carry_examples"])

    edits: list[tuple[int, int, str]] = [(spans[i][1], spans[i][2], "") for i in drop]
    expected = {}
    for k, examples in carry.items():
        _, start, end = spans[k]
        section_html = back[start:end]
        if "</ul>" not in section_html:
            log(f"   ! noteId {note['noteId']}: kept section has no examples list -- skipped.")
            return False
        cut = section_html.rindex("</ul>")
        items = "".join(f"<li>{_isolate_rtl_runs(_isolate_ltr_runs(e))}</li>" for e in examples)
        edits.append((start, end, section_html[:cut] + items + section_html[cut:]))
        expected[k] = rule_sections.SectionRef(refs[k].vid, refs[k].title, refs[k].explanation, refs[k].examples + tuple(examples))

    new_back = back
    for start, end, replacement in sorted(edits, reverse=True):
        new_back = new_back[:start] + replacement + new_back[end:]
    want = [expected.get(i, r) for i, r in enumerate(refs) if i not in drop]
    if rule_sections.parse_sections(new_back) != want or not want:
        log(f"   ! noteId {note['noteId']}: verification of the result failed -- NOT written.")
        return False
    _invoke("updateNoteFields", note={"id": note["noteId"], "fields": {"Back": new_back}})
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--course", default=DEFAULT_COURSE_ID)
    ap.add_argument("--plan", help="apply this (hand-reviewed) plan file instead of recomputing")
    args = ap.parse_args()

    course = get_course(args.course)
    ensure_anki_running(log=log)
    ids = _invoke("findNotes", query=f'"deck:{course.deck_name}::Rules"')
    notes = sorted(_invoke("notesInfo", notes=ids) if ids else [], key=lambda n: n["noteId"])
    for n in notes:
        n["_course_id"] = course.id
    by_id = {n["noteId"]: n for n in notes}
    lesson_no = {l.video_id: i for i, l in enumerate(archive.ordered_lessons(course.id), 1)}

    if args.plan:
        plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    else:
        transcripts: dict[str, str] = {}
        plan = [p for p in (_plan_card(n, transcripts) for n in notes) if p]
        hints = [h for n in notes for h in _title_hints(n)]
        if hints:
            log("Same lesson, probably one sub-topic, but the examples differ (NOT removed -- review by hand):")
            for h in hints:
                log("   ~ " + h)
            log()

    if not plan:
        log(f"No duplicate sections in the {len(notes)} rule card(s) of {course.id}. Nothing to do.")
        return

    _print_plan(plan, lesson_no)
    extra = sum(len(c["sections"]) - 1 for p in plan for c in p["clusters"])
    log(f"\n{len(plan)} card(s), {extra} duplicate section(s) to remove.")

    if not args.apply:
        PLAN_DIR.mkdir(parents=True, exist_ok=True)
        path = PLAN_DIR / f"plan_{datetime.datetime.now():%Y%m%d_%H%M%S}.json"
        path.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"Dry run -- nothing changed. Plan: {path}\nApply with:  python scripts/dedupe_rule_sections.py --apply --plan {path}")
        return

    backup_collection(reason="dedupe_rule_sections", log=log)
    done, touched_vids = 0, set()
    for card_plan in plan:
        note = by_id.get(card_plan["note_id"])
        if note and _apply_card(note, card_plan):
            done += 1
            touched_vids |= {c["vid"] for c in card_plan["clusters"]}
    log(f"\nCleaned {done}/{len(plan)} card(s).")

    # Cycle review pages are generated files: rebuild the ones that already exist for the
    # affected cycles so they show the cleaned cards.
    from flashcards import review
    cycles = sorted({archive.cycle_of(lesson_no[v]) for v in touched_vids if v in lesson_no})
    for cycle_no in cycles:
        if review._review_path(course.id, cycle_no).exists():
            log(f"  rebuilding review page for cycle {cycle_no} ...")
            review.generate_cycle_review(course, cycle_no, log=log)
    if sync():
        log("Sync started; Anki is responding again.")


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("dedupe_rule_sections", main, enabled="--apply" in _sys.argv))
