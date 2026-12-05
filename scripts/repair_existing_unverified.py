"""
Run the self-healing meaning repair (meaning_repair.py) over cards that are ALREADY in the deck and
tagged `meaning-unverified`: find the instructor's own words for each term in that lesson's
transcript, correct the card's meaning to them (code re-checks every excerpt against the transcript),
and drop the tag from cards that are now verified. Cards that stay unverifiable are only REPORTED --
nothing is deleted by this script.

    python scripts/repair_existing_unverified.py            # dry run
    python scripts/repair_existing_unverified.py --apply    # backup, update meanings, fix tags
    python scripts/repair_existing_unverified.py --all      # dry run over EVERY vocabulary card (one model call
                                                            # per lesson: spends the daily Gemini quota)

Progress is checkpointed per model call (the gateway's answer cache, data/ai_cache): if the quota closes or the model is down in the
middle, the lessons not reached are LISTED (their cards are left untouched) and a re-run continues from where it
stopped -- every answer already received is reused, no call is repeated, and --apply decides from exactly the
answers the dry run saw.

You normally never run this by hand: deck_health_check.py (scheduled daily) calls run(apply=True).
"""
from __future__ import annotations

import argparse
import collections
import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
sys.path.insert(0, "scripts")

from flashcards.config import load_env  # noqa: E402

load_env()

import audit_cards as ac  # noqa: E402
from flashcards import archive  # noqa: E402
from flashcards.anki import _invoke, backup_collection, ensure_anki_running, sync  # noqa: E402
from flashcards.extractor import VocabItem  # noqa: E402
from flashcards.grounding import ground_items  # noqa: E402
from flashcards.meaning_repair import repair_and_filter  # noqa: E402

MAX_UNREACHED_STREAK = 3  # consecutive lessons the model could not be reached for: stop instead of hammering it


def run(apply: bool, log=print, scope: str = "tagged") -> dict:
    """Repairs every card tagged `meaning-unverified`. Lifecycle of that tag:
         meaning-unverified --(repair verifies it)--------> tag removed (meaning = instructor's words)
         meaning-unverified --(repair cannot verify it)---> meaning-needs-review (terminal, never retried
                                                            automatically, listed by deck_health_check)
    so a card can never sit in the deck half-checked forever, and no run is repeated for nothing."""
    cards = [c for c in ac.load_cards() if c["category"] == "vocabulary"
             and (scope == "all" or "meaning-unverified" in c["tags"])]
    log(f"{len(cards)} card(s) " + ("(every vocabulary card)" if scope == "all" else "tagged meaning-unverified"))
    result = {"checked": len(cards), "verified": 0, "updated": 0, "needs_review": []}
    if not cards:
        return result
    by_vid = collections.defaultdict(list)
    for c in cards:
        by_vid[c["vid"]].append(c)

    updates, verified_ok, leftover = [], [], []
    unreached, streak = [], 0
    for vid, group in by_vid.items():
        lesson = archive.get_lesson(ac.PROFILE.id, vid) if vid else None
        transcript = (lesson.transcript_text or "") if lesson else ""
        if not transcript:
            leftover += [(c, "no transcript linked") for c in group]
            continue
        items, owner = [], {}
        for c in group:
            item, _, _ = ac.parse_back(c["back"], c["term"], "vocabulary")
            vi = VocabItem(term=c["term"], meaning=item.meaning, meaning_source=item.meaning, category="vocabulary")
            items.append(vi)
            owner[id(vi)] = (c, item.meaning)
        everything = list(items)
        ground_items(items, transcript)
        if streak >= MAX_UNREACHED_STREAK:
            unreached.append(vid)
            continue
        try:
            repair_and_filter(ac.PROFILE, items, transcript, log=lambda m: log("   " + m), video_id=None,
                              select_all=(scope == "all"), strict=True)  # --all re-selects EVERY gloss
            streak = 0
        except RuntimeError as e:
            streak += 1
            unreached.append(vid)
            log(f"  lesson {vid}: model not reachable ({e}) -- its cards are left untouched")
            continue
        kept = {id(i) for i in items}
        for vi in everything:
            c, old_meaning = owner[id(vi)]
            if id(vi) not in kept:
                leftover.append((c, "no checkable meaning from the instructor"))
            elif vi.meaning_status == "verified":
                verified_ok.append(c)
                if vi.meaning != old_meaning:
                    # The selection engine chose the instructor's gloss and the code copied it from the
                    # transcript (grounding.locate): adopt it whatever its length. No length heuristic.
                    updates.append({"id": c["id"], "term": c["term"], "category": "vocabulary", "meaning": vi.meaning, "old": old_meaning})
            else:
                leftover.append((c, "meaning differs from the instructor's words"))

    for u in updates:
        log(f"  [{u['id']}] {u['term']!r}: {u['old']!r} -> {u['meaning']!r}")
    for c, why in leftover:
        log(f"  NEEDS REVIEW: {c['term']!r} ({why})")
    result.update(verified=len(verified_ok), updated=len(updates), needs_review=[c["term"] for c, _ in leftover],
                  unreached_lessons=len(unreached))
    if unreached:
        log(f"  WARNING: {len(unreached)} lesson(s) not reached (model unavailable or quota closed): {unreached}. "
            f"Re-run to continue: answers already received are cached, no call is repeated.")

    if apply and (verified_ok or updates or leftover):
        backup_collection(reason="repair_unverified", log=log)
        seen: dict[str, str] = {}
        for u in updates:
            ac.apply_change(u, seen)
        if verified_ok:
            _invoke("removeTags", notes=[c["id"] for c in verified_ok], tags="meaning-unverified")
        if leftover:
            ids = [c["id"] for c, _ in leftover]
            _invoke("removeTags", notes=ids, tags="meaning-unverified")
            _invoke("addTags", notes=ids, tags="meaning-needs-review")
        sync()
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--all", action="store_true", help="check every vocabulary card, not only the tagged ones")
    args = ap.parse_args()
    ensure_anki_running(log=print)
    run(args.apply, scope="all" if args.all else "tagged")


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("repair_existing_unverified", main, enabled="--apply" in _sys.argv))
