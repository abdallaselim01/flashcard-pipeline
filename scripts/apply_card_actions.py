"""Apply an ADJUDICATED list of card actions, each one backed by what the teacher actually says.

The decisions file (data/audit_audio/decisions/*.json) is a list of
    {"note_id", "card", "action": "retag", "vid", "evidence"}     -- put a card that lost its lesson tags back
    {"note_id", "card", "action": "remove", "evidence"}           -- a card for something he never taught
    {"note_id", "card", "action": "restore", "vid", "evidence"}   -- a card wrongly suspended as `not-in-lesson`:
                                                                     it is taught, in ANOTHER lesson than its tag says
and each is applied only when the transcripts agree:
  * retag : the card has NO lesson tag yet, and that lesson's audio transcript really says the term;
  * remove: in NO lesson does his speech support the card's meaning next to its term
            (audio_audit.meaning_check is "absent", "none" or "global" everywhere).
  * restore: the card is suspended as `not-in-lesson`, and the lesson named really teaches it: the pipeline
            extracted it from that lesson's audio (its snapshot), or his words next to the term support the
            card's meaning (meaning_check "full"/"partial"). Unsuspending and retagging keep the review history.
A card with review history is never deleted: it is suspended and tagged `not-in-lesson` (the study
history is not destroyed behind the person's back), exactly as scripts/card_ops.py does.

A snapshot made under other prompts or API settings than the current ones is ignored (only `restore` uses snapshots, and
without one it falls back to the transcript check); `--refresh` re-extracts such lessons first, pushing nothing.

DRY RUN by default; --apply backs up the Anki collection first, rebuilds the review pages of the touched
cycles (a retag moves a card into a cycle) and syncs.

    python scripts/apply_card_actions.py data/audit_audio/decisions/untagged_20261010.json
    python scripts/apply_card_actions.py data/audit_audio/decisions/untagged_20261010.json --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from flashcards.audio_audit import meaning_check, term_status  # noqa: E402
from flashcards.termkey import terms_match  # noqa: E402

_NOT_TAUGHT = ("absent", "none", "global")


def log(msg: str = "") -> None:
    print(msg, flush=True)


def judge_action(decision: dict, note: dict | None, meaning: str, transcripts: dict[str, str],
                 extracted: dict[str, list[str]] | None = None) -> tuple[str, str]:
    """("apply" | "skip", reason). Pure: `note` is the Anki notesInfo dict, `transcripts` maps video id -> text,
    `extracted` maps video id -> the terms the pipeline extracted from that lesson's audio (its snapshot)."""
    if note is None:
        return "skip", "the card no longer exists"
    tags = note.get("tags", [])
    term = decision["card"]
    if decision["action"] == "retag":
        if any(t.startswith("vid_") for t in tags):
            return "skip", "the card already has a lesson tag"
        text = transcripts.get(decision["vid"])
        if not text:
            return "skip", "that lesson has no audio transcript to check against"
        lines = [ln for ln in text.splitlines() if ln.strip()]
        if term_status(term, lines) == "absent":
            return "skip", "that lesson's transcript never says the term"
        return "apply", "the lesson's transcript says the term"
    if decision["action"] == "restore":
        if "not-in-lesson" not in tags:
            return "skip", "the card is not suspended as not-in-lesson"
        vid = decision["vid"]
        if any(terms_match(term, t) for t in (extracted or {}).get(vid, [])):
            return "apply", "the pipeline extracts it from that lesson's audio"
        text = transcripts.get(vid)
        if not text:
            return "skip", "that lesson has no audio transcript to check against"
        verdict = meaning_check(text, term, meaning)
        if verdict in ("full", "partial"):
            return "apply", f"his words next to the term support the meaning ({verdict})"
        return "skip", f"that lesson does not support it ({verdict})"
    if decision["action"] == "remove":
        if "not-in-lesson" in tags:
            return "skip", "already suspended as not-in-lesson"
        for vid, text in transcripts.items():
            verdict = meaning_check(text, term, meaning)
            if verdict not in _NOT_TAUGHT:
                return "skip", f"a lesson supports it ({verdict}): {vid}"
        return "apply", "no lesson supports its meaning next to the term"
    return "skip", f"unknown action {decision['action']!r}"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("decisions")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="first re-extract the lessons whose snapshot is stale (pushes nothing; may cost model calls)")
    ap.add_argument("--course", help="course id (default: the project's default course)")
    args = ap.parse_args()

    from flashcards.config import load_env

    load_env()
    from flashcards import archive, review
    from flashcards.anki import _invoke, backup_collection, ensure_anki_running, sync
    from flashcards.audio_audit import _clean
    from flashcards.cardedit import parse_back
    from flashcards.courses import DEFAULT_COURSE_ID, get_course
    import card_ops

    course = get_course(args.course or DEFAULT_COURSE_ID)
    decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8-sig"))
    ensure_anki_running(log=log)
    ordered = archive.ordered_lessons(course.id)
    transcripts = {r.video_id: (r.transcript_text or "") for r in ordered if r.content_type == "audio_transcript"}
    number = {r.video_id: n for n, r in enumerate(ordered, 1)}

    from flashcards.extraction_snapshot import is_current, load_snapshot
    from flashcards.pipeline import refresh_stale_snapshots

    if args.refresh:
        refresh_stale_snapshots(course.id, log=log)
    extracted = {}
    stale = 0
    for r in ordered:
        snap = load_snapshot(course.id, r.video_id)
        if snap and is_current(snap):
            extracted[r.video_id] = [i["term"] for i in snap["items"]]
        elif snap:
            stale += 1
    if stale:
        log(f"{stale} snapshot(s) made under other prompts or API settings are ignored (--refresh re-extracts them).")

    plan = []
    for d in decisions:
        info = _invoke("notesInfo", notes=[d["note_id"]])
        note = info[0] if info and info[0].get("noteId") else None
        meaning = ""
        if note:
            meaning = parse_back(note["fields"]["Back"]["value"], _clean(note["fields"]["Front"]["value"]), "vocabulary")[0].meaning
        verdict, reason = judge_action(d, note, meaning, transcripts, extracted)
        plan.append((d, verdict, reason, note))
        where = f" -> L{number[d['vid']]}" if d["action"] in ("retag", "restore") else ""
        log(f"  {'APPLY' if verdict == 'apply' else 'SKIP '} {d['action']:<6} {d['card']}{where}\n         {reason}")

    todo = [(d, note) for d, v, _, note in plan if v == "apply"]
    log(f"\n{len(todo)} to apply, {len(plan) - len(todo)} skipped.")
    if not args.apply:
        log("Dry run -- nothing changed. Re-run with --apply.")
        return 0
    if not todo:
        return 0

    backup_collection(reason="apply_card_actions", log=log)
    touched: set[int] = set()
    for d, note in todo:
        if d["action"] == "restore":
            cards = _invoke("findCards", query=f"nid:{d['note_id']}")
            _invoke("unsuspend", cards=cards)
            stale = [t for t in note["tags"] if t == "not-in-lesson" or t.startswith(("vid_", "lesson_", "cycle_"))]
            _invoke("removeTags", notes=[d["note_id"]], tags=" ".join(stale))
            _invoke("addTags", notes=[d["note_id"]], tags=" ".join(archive.lesson_tags(course.id, d["vid"])))
            touched.add(number[d["vid"]])
            touched.update(int(t[7:]) for t in note["tags"] if t.startswith("lesson_"))
            log(f"  restored: {d['card']} -> lesson {number[d['vid']]} (unsuspended; review history kept)")
        elif d["action"] == "retag":
            _invoke("addTags", notes=[d["note_id"]], tags=" ".join(archive.lesson_tags(course.id, d["vid"])))
            touched.add(number[d["vid"]])
            log(f"  retagged: {d['card']} -> lesson {number[d['vid']]}")
        else:
            log(f"  {d['card']}: {card_ops.apply_delete({'note_id': d['note_id']})}")
    for cycle_no in sorted({archive.cycle_of(n) for n in touched}):
        if review._review_path(course.id, cycle_no).exists():
            log(f"  rebuilding review page for cycle {cycle_no} ...")
            review.generate_cycle_review(course, cycle_no, log=log)
    if sync():
        log("Sync started; Anki is responding again.")
    return 0


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("apply_card_actions", main, enabled="--apply" in _sys.argv))
