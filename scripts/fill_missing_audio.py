"""Give the cards that were added WITHOUT audio their audio.

push_new_items adds a card without audio when the TTS service refuses (it did: Microsoft's Edge TTS
answered 403 to a burst of requests during the lesson-12 replay), so the failure is non-fatal for the
lesson but leaves holes in the deck. This script finds them -- a vocabulary/differences note whose Front
has no [sound:], or a vocabulary note whose example sentences have no audio -- and generates the audio
through the SAME code path the pipeline uses (anki._store_audio: same voice, same file names, same
collision guard), so a filled card is indistinguishable from one that worked the first time.

It is gentle with the service on purpose: a pause between requests, and it STOPS after two cards in a
row fail (the service is still refusing -- hammering it is what gets the block extended).

DRY RUN by default; --apply backs up the collection first.

    python scripts/fill_missing_audio.py
    python scripts/fill_missing_audio.py --apply
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

_SOUND = re.compile(r"\[sound:[^\]]+\]")
_KINDS = ("vocabulary", "differences")
STOP_AFTER_FAILURES = 2


def log(msg: str = "") -> None:
    print(msg, flush=True)


def missing_audio(note: dict) -> dict | None:
    """What audio one note lacks, or None. Pure: reads the note dict only.
    {"note_id", "term", "front", "need_term": bool, "examples": [(index, sentence), ...]}"""
    from flashcards.audio_audit import _clean
    from flashcards.cardedit import parse_back

    tags = note.get("tags", [])
    if not any(k in tags for k in _KINDS):
        return None
    front = note["fields"]["Front"]["value"]
    back = note["fields"]["Back"]["value"]
    term = _clean(front)
    need_term = not _SOUND.search(front)
    examples: list[tuple[int, str]] = []
    if "vocabulary" in tags:  # a differences card has its own layout: only its term audio is handled here
        item, example_tag, teacher_tags = parse_back(back, term, "vocabulary")
        if item.example:
            pairs = [(item.example, example_tag)] + [(e.sentence, t) for e, t in zip(item.teacher_examples, teacher_tags)]
            examples = [(i, s) for i, (s, t) in enumerate(pairs) if not t]
    if not need_term and not examples:
        return None
    return {"note_id": note["noteId"], "term": term, "front": front, "need_term": need_term, "examples": examples}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--course", help="course id (default: the project's default course)")
    ap.add_argument("--pause", type=float, default=2.0, help="seconds between two TTS requests")
    args = ap.parse_args()

    from flashcards.config import load_env

    load_env()
    from flashcards.anki import _invoke, _store_audio, backup_collection, ensure_anki_running, sync
    from flashcards.cardedit import parse_back, render, roundtrip_ok
    from flashcards.courses import DEFAULT_COURSE_ID, get_course

    course = get_course(args.course or DEFAULT_COURSE_ID)
    ensure_anki_running(log=log)
    ids = _invoke("findNotes", query=f'"deck:{course.deck_name}"')
    notes = _invoke("notesInfo", notes=ids) if ids else []
    todo = [m for m in map(missing_audio, notes) if m]
    if not todo:
        log("Every card has its audio.")
        return 0
    for m in todo:
        what = (["term"] if m["need_term"] else []) + [f"{len(m['examples'])} example(s)"] * bool(m["examples"])
        log(f"  {m['term']:<22} missing: {', '.join(what)}")
    log(f"\n{len(todo)} card(s) lack audio.")
    if not args.apply:
        log("Dry run -- nothing changed. Re-run with --apply.")
        return 0

    backup_collection(reason="fill_missing_audio", log=log)
    by_id = {n["noteId"]: n for n in notes}
    seen_hashes: dict[str, str] = {}
    filled = failed_in_a_row = 0
    for m in todo:
        note = by_id[m["note_id"]]
        fields: dict[str, str] = {}
        got_any = False
        if m["need_term"]:
            tag = _store_audio(m["term"], course.tts_voice, course.id, seen_hashes, log=log)
            if tag:
                fields["Front"] = f"{m['front'].strip()} {tag}"
                got_any = True
            time.sleep(args.pause)
        if m["examples"]:
            back = note["fields"]["Back"]["value"]
            if not roundtrip_ok(back, m["term"], "vocabulary"):
                log(f"    skipped the examples of '{m['term']}': rebuilding its back does not reproduce it, so it is not safe to touch")
            else:
                item, example_tag, teacher_tags = parse_back(back, m["term"], "vocabulary")
                new_example, new_teacher = example_tag, list(teacher_tags)
                for index, sentence in m["examples"]:
                    tag = _store_audio(sentence, course.tts_voice, course.id, seen_hashes, log=log)
                    time.sleep(args.pause)
                    if not tag:
                        continue
                    got_any = True
                    if index == 0:
                        new_example = tag
                    else:
                        new_teacher[index - 1] = tag
                if (new_example, new_teacher) != (example_tag, teacher_tags):
                    fields["Back"] = render(item, new_example, new_teacher)
        if fields:
            _invoke("updateNoteFields", note={"id": m["note_id"], "fields": fields})
        if got_any:
            filled += 1
            failed_in_a_row = 0
            log(f"  filled: {m['term']}")
        else:
            failed_in_a_row += 1
            log(f"  still no audio: {m['term']}")
            if failed_in_a_row >= STOP_AFTER_FAILURES:
                log(f"\nStopped after {STOP_AFTER_FAILURES} failures in a row: the TTS service is still refusing requests. "
                    "Run this again later; it only touches cards that still lack audio.")
                break
    log(f"\nFilled {filled} of {len(todo)} card(s).")
    if filled and sync():
        log("Sync started; Anki is responding again.")
    return 0 if filled == len(todo) else 1


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("fill_missing_audio", main, enabled="--apply" in _sys.argv))
