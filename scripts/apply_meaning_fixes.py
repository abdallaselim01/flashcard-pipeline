"""Apply an ADJUDICATED list of meaning fixes to the deck (each one judged against the teacher's own words).

The decisions file (data/audit_audio/decisions/*.json) is a list of
    {"note_id", "lesson", "vid", "card", "expect_old", "new", "evidence", ["unverified_ok"]}
A decision is applied only when ALL of these hold, otherwise it is skipped with the reason:
  * the card still has the meaning that was judged (`expect_old`)  -- nothing changed under us;
  * every alternative of the new meaning occurs in the lesson's audio transcript -- the new meaning is
    the teacher's own words, never a model's or anybody's paraphrase. (`unverified_ok` is the one
    explicit, written-down exception, e.g. the correct spelling of a word the transcript misspelt);
  * the card rebuilds from its parts without loss (the same guard card_ops uses).

DRY RUN by default; --apply backs up the Anki collection first, rebuilds the review pages of the
touched cycles and syncs.

    python scripts/apply_meaning_fixes.py data/audit_audio/decisions/meaning_fixes_20261010.json
    python scripts/apply_meaning_fixes.py data/audit_audio/decisions/meaning_fixes_20261010.json --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from flashcards.audio_audit import ungrounded_alternatives  # noqa: E402


def log(msg: str = "") -> None:
    print(msg, flush=True)


def judge(decision: dict, current_meaning: str | None, transcript_text: str) -> tuple[str, str]:
    """("apply" | "skip", reason) for one decision. Pure: no Anki, no files."""
    if current_meaning is None:
        return "skip", "the card no longer exists"
    if current_meaning == decision["new"]:
        return "skip", "already has this meaning"
    if current_meaning != decision["expect_old"]:
        return "skip", f"the card changed since it was judged (now: {current_meaning})"
    if not transcript_text:
        return "skip", "the lesson has no audio transcript to check against"
    if decision.get("unverified_ok"):
        return "apply", f"exception: {decision['unverified_ok']}"
    missing = ungrounded_alternatives(transcript_text, decision["new"])
    if missing:
        return "skip", "not in the teacher's words: " + " | ".join(missing)
    return "apply", "every part is in the teacher's words"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("decisions")
    ap.add_argument("--apply", action="store_true")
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
    decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8-sig"))   # -sig: tolerate a BOM from hand edits
    ensure_anki_running(log=log)
    lessons = {rec.video_id: (n, rec) for n, rec in enumerate(archive.ordered_lessons(course.id), 1)}

    plan = []
    for d in decisions:
        info = _invoke("notesInfo", notes=[d["note_id"]])
        note = info[0] if info and info[0].get("noteId") else None
        current = None
        if note:
            term = _clean(note["fields"]["Front"]["value"])
            current = parse_back(note["fields"]["Back"]["value"], term, "vocabulary")[0].meaning
        n, rec = lessons[d["vid"]]
        verdict, reason = judge(d, current, rec.transcript_text or "")
        plan.append((n, d, verdict, reason))
        mark = "APPLY" if verdict == "apply" else "SKIP "
        log(f"  [{n:>2}] {mark} {d['card']}:  {current}  ->  {d['new']}\n         {reason}")

    todo = [(n, d) for n, d, v, _ in plan if v == "apply"]
    log(f"\n{len(todo)} to apply, {len(plan) - len(todo)} skipped.")
    if not args.apply:
        log("Dry run -- nothing changed. Re-run with --apply.")
        return 0
    if not todo:
        return 0

    backup_collection(reason="apply_meaning_fixes", log=log)
    touched: set[int] = set()
    done = 0
    for n, d in todo:
        outcome = card_ops.apply_gloss({"note_id": d["note_id"], "new": d["new"]})
        log(f"  [{n:>2}] {d['card']}: {outcome}")
        if outcome == "done":
            done += 1
            touched.add(n)
    log(f"\nApplied {done}/{len(todo)}.")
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

    raise SystemExit(run_locked_main("apply_meaning_fixes", main, enabled="--apply" in _sys.argv))
