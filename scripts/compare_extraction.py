"""Compare, lesson by lesson, the cards in Anki with what the pipeline extracts from the lesson's audio.

Each replay saves what the pipeline extracted (data/audit_audio/extractions/). A snapshot made under other prompts or API
settings than the current ones is skipped, because it would show a stale picture; `--refresh` re-extracts those lessons first
(nothing is pushed; an unchanged lesson costs no model call, a changed one about 8, and it stops at the daily quota).
For every lesson with a snapshot this prints, and saves under data/audit_audio/compare/:

  both                 in Anki AND extracted this time -- nothing to do
  only_anki            in Anki, but the pipeline did NOT extract it from the audio. Either the card is wrong
                       (a mis-heard word, a meaning he never said) or it was never taught in this lesson.
                       These are what to review; each comes with audio_audit.meaning_check, which says
                       whether his words next to the term support the card's meaning ("absent" = he never
                       says the term). Cards already suspended as `not-in-lesson` are listed apart.
  extracted_elsewhere  extracted, and a card exists, but tagged to another lesson or to none -- a retag
                       candidate, or the same word taught twice
  extracted_missing    extracted but in no card of the deck (it was skipped, e.g. as unverified)

A duplicate is never a problem here: the pipeline ignores it when it pushes. Nothing in Anki is changed.

    python scripts/compare_extraction.py              # every lesson that has a snapshot
    python scripts/compare_extraction.py --lessons 1,2
    python scripts/compare_extraction.py --refresh    # re-extract the stale ones first
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flashcards.termkey import terms_match  # noqa: E402


def log(msg: str = "") -> None:
    print(msg, flush=True)


def compare(lesson_cards: list[dict], deck_cards: list[dict], items: list[dict]) -> dict:
    """Pure. lesson_cards: this lesson's cards [{"note_id","term","meaning","tags"}]; deck_cards: every card
    of the deck (same shape); items: the snapshot's extracted items [{"term",...}]."""
    live = [c for c in lesson_cards if "not-in-lesson" not in c["tags"]]
    suspended = [c for c in lesson_cards if "not-in-lesson" in c["tags"]]
    both = [c for c in live if any(terms_match(c["term"], i["term"]) for i in items)]
    only_anki = [c for c in live if c not in both]
    elsewhere, missing = [], []
    for i in items:
        if any(terms_match(c["term"], i["term"]) for c in lesson_cards):
            continue
        hits = [c for c in deck_cards if terms_match(c["term"], i["term"])]
        (elsewhere if hits else missing).append({"term": i["term"], "meaning": i.get("meaning", ""),
                                                 "cards": [c["note_id"] for c in hits]})
    return {"both": both, "only_anki": only_anki, "suspended": suspended,
            "extracted_elsewhere": elsewhere, "extracted_missing": missing}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--lessons", help="lesson numbers, comma separated (default: every lesson with a snapshot)")
    ap.add_argument("--course", help="course id (default: the project's default course)")
    ap.add_argument("--refresh", action="store_true", help="first re-extract the lessons whose snapshot is stale (pushes nothing; may cost model calls)")
    args = ap.parse_args()

    from flashcards.config import load_env

    load_env()
    from flashcards import archive
    from flashcards.anki import _invoke, ensure_anki_running
    from flashcards.audio_audit import meaning_check, term_status
    from flashcards.cardedit import parse_back
    from flashcards.courses import DEFAULT_COURSE_ID, get_course
    from flashcards.extraction_snapshot import is_current, load_snapshot
    from flashcards.pipeline import refresh_stale_snapshots
    from flashcards.termkey import plain_front

    course = get_course(args.course or DEFAULT_COURSE_ID)
    ensure_anki_running(log=log)
    if args.refresh:
        refresh_stale_snapshots(course.id, log=log)
    wanted = {int(x) for x in args.lessons.split(",")} if args.lessons else None

    ids = _invoke("findNotes", query=f'"deck:{course.deck_name}"')
    deck_cards = []
    for nt in _invoke("notesInfo", notes=ids):
        if not any(t in nt["tags"] for t in ("vocabulary", "differences")):
            continue
        term = plain_front(nt["fields"]["Front"]["value"])
        meaning = ""
        if "vocabulary" in nt["tags"]:
            meaning = parse_back(nt["fields"]["Back"]["value"], term, "vocabulary")[0].meaning
        deck_cards.append({"note_id": nt["noteId"], "term": term, "meaning": meaning, "tags": nt["tags"]})

    out_dir = ROOT / "data" / "audit_audio" / "compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    log(f"{'lesson':>6} {'anki':>5} {'extracted':>9} {'both':>5} {'only_anki':>9} {'suspended':>9} {'elsewhere':>9} {'missing':>7}")
    totals = {"only_anki": 0, "elsewhere": 0, "missing": 0}
    stale: list[int] = []
    details = []
    for n, rec in enumerate(archive.ordered_lessons(course.id), 1):
        if wanted and n not in wanted:
            continue
        snap = load_snapshot(course.id, rec.video_id)
        if not snap:
            continue
        if not is_current(snap):
            stale.append(n)
            continue
        tag = f"vid_{rec.video_id}"
        lesson_cards = [c for c in deck_cards if tag in c["tags"]]
        result = compare(lesson_cards, deck_cards, snap["items"])
        lines = [ln for ln in (rec.transcript_text or "").splitlines() if ln.strip()]
        for c in result["only_anki"]:
            # a differences card ("lane vs. aisle") has no single meaning to check: only whether he says its terms
            c["meaning_check"] = (meaning_check(rec.transcript_text or "", c["term"], c["meaning"]) if c["meaning"]
                                  else "terms-" + term_status(c["term"], lines))
        (out_dir / f"{course.id}_L{n:02d}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"{n:>6} {len(lesson_cards):>5} {len(snap['items']):>9} {len(result['both']):>5} {len(result['only_anki']):>9} "
            f"{len(result['suspended']):>9} {len(result['extracted_elsewhere']):>9} {len(result['extracted_missing']):>7}")
        totals["only_anki"] += len(result["only_anki"])
        totals["elsewhere"] += len(result["extracted_elsewhere"])
        totals["missing"] += len(result["extracted_missing"])
        details.append((n, result))
    if stale:
        log(f"\n{len(stale)} lesson(s) skipped, their snapshot was made under other prompts or API settings: "
            + ", ".join(f"L{n}" for n in stale) + ". Run with --refresh to re-extract them.")
    if not details:
        log("No current snapshots -- run with --refresh first.")
        return 1
    log(f"\nTOTAL  only_anki={totals['only_anki']}  extracted_elsewhere={totals['elsewhere']}  extracted_missing={totals['missing']}")
    for n, result in details:
        if result["only_anki"]:
            log(f"\nL{n}: in Anki but not extracted from the audio:")
            for c in result["only_anki"]:
                log(f"  #{c['note_id']} {c['term']}  =  {c['meaning']}   [{c['meaning_check']}]")
        if result["extracted_elsewhere"]:
            log(f"L{n}: extracted, but the card belongs to another lesson / none: " + ", ".join(e["term"] for e in result["extracted_elsewhere"]))
        if result["extracted_missing"]:
            log(f"L{n}: extracted, in no card: " + ", ".join(e["term"] for e in result["extracted_missing"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
