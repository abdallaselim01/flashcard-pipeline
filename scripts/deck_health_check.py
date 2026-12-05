"""
Consolidated deck-health checker -- replaces the growing pile of one-off
audit_*/check_*/verify_* scripts this project accumulated over time (each
written reactively, after a specific data-corruption bug was noticed by
chance: differences cards with a mismatched compare term, e.g.
"faint vs. pass out" whose Back actually talked about "sip vs. gulp";
orphaned/missing TTS media files; etc).

Run this anytime you want a health snapshot instead of waiting to notice a
problem by accident:

    python scripts/deck_health_check.py [--notify]

--notify sends a Windows toast notification when the check found something
(used by the daily scheduled task -- see src/flashcards/tasks.py); a clean day
stays silent. Without --notify (plain manual run), only the console output is
produced -- no notification, since you're already watching it run.

Exit code is 0 if everything is clean, 1 if any check found something,
2 if it could not run at all (Anki unreachable, a crash) -- so it's also usable as a quick
pass/fail gate (e.g. right after a big
migration script, in addition to that script's own --dry-run check).

Checks performed:
  1. Compare-term consistency: for any note whose Front looks like
     "X vs. Y" (2+ terms), every term must actually appear in that same
     note's Back field. Catches the exact class of bug found in the
     "differences" migration (a Front/Back pairing that doesn't match,
     most likely a stale/corrupted note).
  2. Missing media: any [sound:...] tag or <audio ... src="..."> reference
     in any field of any note in the whole collection, where the
     referenced file does not actually exist in collection.media.
  3. Orphan media: audio files that exist in collection.media but are not
     referenced by ANY note field in the whole collection (dead weight,
     usually left behind by a note that was edited or deleted after its
     audio was generated).
  4. Empty Back fields: notes in our course decks whose Back field is
     empty or whitespace-only -- a strong signal a push partially failed.

  5. Card quality (English course): duplicate cards (same expression up to inflection/spacing
     within a lesson, or identical differences cards), a verb-initial term left in an inflected
     form ("cried with joy" instead of "cry with joy"), a differences row without the plain
     Arabic gloss of its word, and a multi-word expression with no example at all. These are the
     defect classes the extraction prompt/schema prevent; this is the safety net that notices if
     one ever slips through again (fix with scripts/audit_cards.py).

  6. Missing audio: a vocabulary/differences card (or a vocabulary card's example sentence) with no
     audio -- push_new_items adds the card anyway when the TTS service refuses. Fix with
     scripts/fill_missing_audio.py --apply.

Self-repair: before it reports, the check repairs what a script can repair -- audio missing from cards (fill_missing_audio.py),
repeated rule sections (dedupe_rule_sections.py), lesson audio stored twice (dedupe_audio.py) and the card-quality defects
audit_cards.py fixes (the model is asked only about the lessons that have one, never about the whole deck). Each script backs
the collection up before it writes, and the checks run again afterwards, so only what is left is reported.

Checks 2 and 3 intentionally scan the ENTIRE collection (not just our
3 course decks) so they can't misreport plain "unreferenced" audio that
actually belongs to some completely unrelated deck/note-type as an
"orphan" of this project.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import traceback

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # lets the auto-repair import its sibling script
from flashcards.config import load_env  # noqa: E402

load_env()  # the scheduled run has no shell environment: the project's .env (it wins over any OS variable) holds the Gemini keys
from flashcards.anki import _invoke, AnkiConnectError, ensure_anki_running, close_anki, _is_anki_reachable  # noqa: E402
from flashcards import archive  # noqa: E402
from flashcards.courses import COURSES  # noqa: E402

_SOUND_TAG_RE = re.compile(r"\[sound:([^\]]+)\]")
_AUDIO_SRC_RE = re.compile(r'<audio[^>]*\ssrc="([^"]+)"')


def _strip_tags(html: str) -> str:
    text = re.sub(r"<audio.*?</audio>", " ", html, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", " ", text)
    # Anki's own [sound:...] markup is not HTML, so the <...> strip above
    # never touches it -- remove it separately, or it ends up glued onto
    # the last split term below and makes every comparison card look
    # broken (the sound file name obviously never appears in Back).
    text = re.sub(r"\[sound:[^\]]+\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_media_refs(text: str) -> set[str]:
    return set(_SOUND_TAG_RE.findall(text)) | set(_AUDIO_SRC_RE.findall(text))


def _split_compare_terms(front_plain: str) -> list[str] | None:
    """"bake vs. roast" -> ["bake", "roast"]; also handles 3+ way
    comparisons ("hotel vs. hostel vs. motel"). Returns None if the Front
    doesn't look like a comparison at all."""
    if not re.search(r"\bvs\.?\b", front_plain, flags=re.IGNORECASE):
        return None
    parts = re.split(r"\s+vs\.?\s+", front_plain, flags=re.IGNORECASE)
    terms = [p.strip().lower() for p in parts if p.strip()]
    return terms if len(terms) >= 2 else None


def check_compare_term_consistency(all_course_notes: list[dict]) -> list[str]:
    problems = []
    for n in all_course_notes:
        fields = n["fields"]
        if "Front" not in fields or "Back" not in fields:
            continue
        front_plain = _strip_tags(fields["Front"]["value"])
        terms = _split_compare_terms(front_plain)
        if not terms:
            continue
        back_plain = _strip_tags(fields["Back"]["value"]).lower()
        missing = [t for t in terms if t not in back_plain]
        if missing:
            problems.append(
                "noteId {}: Front says \"{}\" but Back is missing the term(s) {} -- "
                "possible Front/Back mismatch.".format(n["noteId"], front_plain, missing)
            )
    return problems


def check_media(all_notes_everywhere: list[dict]) -> tuple[list[str], list[str]]:
    referenced: set[str] = set()
    for n in all_notes_everywhere:
        for field in n["fields"].values():
            referenced |= _extract_media_refs(field["value"])

    actual_files = set(_invoke("getMediaFilesNames", pattern="*"))

    missing = sorted(referenced - actual_files)
    # Only flag orphan *audio* files -- collection.media also legitimately
    # holds images and other note-type assets this project never touches.
    orphan = sorted(
        f for f in (actual_files - referenced)
        if f.lower().endswith((".mp3", ".wav", ".ogg", ".m4a"))
    )
    return missing, orphan


def check_empty_backs(all_course_notes: list[dict]) -> list[str]:
    problems = []
    for n in all_course_notes:
        back = n["fields"].get("Back", {}).get("value", "")
        if not _strip_tags(back):
            front_plain = _strip_tags(n["fields"].get("Front", {}).get("value", ""))
            problems.append("noteId {} (Front: \"{}\"): Back field is empty.".format(n["noteId"], front_plain))
    return problems


_PARTICLES = {"with", "in", "on", "at", "to", "for", "from", "up", "out", "off", "over", "into", "as", "of",
              "the", "a", "an", "one's", "someone", "something", "my", "his", "her", "your", "their", "our"}
_PARTICIPIAL_PHRASES = {"covered in"}  # adjective phrases that are legitimately taught inflected


def check_card_quality(all_course_notes: list[dict]) -> tuple[list[str], list[str], set[str]]:
    """Returns (problems, warnings, fixable_lessons). Problems fail the check; warnings are informational (a
    multi-word expression can legitimately have no instructor example). fixable_lessons are the video ids of the
    lessons with a defect scripts/audit_cards.py repairs (an inflected term, a differences row without its gloss)."""
    from flashcards.courses import DEFAULT_COURSE_ID
    from flashcards.termkey import IRREGULAR, plain_front, terms_match

    problems: list[str] = []
    warnings: list[str] = []
    fixable: set[str] = set()
    cards = []
    for n in all_course_notes:
        tags = n.get("tags", [])
        if DEFAULT_COURSE_ID not in tags or "rule" in tags or "story" in tags:
            continue
        cards.append({
            "id": n["noteId"], "term": plain_front(n["fields"]["Front"]["value"]),
            "back": n["fields"]["Back"]["value"], "diff": "differences" in tags,
            "vid": next((t for t in tags if t.startswith("vid_")), ""),
        })

    # Two DIFFERENT terms of one lesson with the identical Arabic meaning: sometimes real synonyms
    # (shrimp / prawn), sometimes the extractor mis-hearing one word as another (a "trowel" card
    # that just repeated the "hoe" meaning). Informational -- a human decides.
    from flashcards.cardedit import compare_rows_without_gloss, parse_back
    from flashcards.grounding import normalize
    by_meaning: dict[tuple[str, str], list[dict]] = {}
    for c in cards:
        if c["diff"] or not c["vid"]:
            continue
        item, _, _ = parse_back(c["back"], c["term"], "vocabulary")
        key = normalize(item.meaning)
        if len(key) >= 4:
            by_meaning.setdefault((c["vid"], key), []).append(c)
    for group in by_meaning.values():
        if len({g["term"].lower() for g in group}) > 1:
            warnings.append("same Arabic meaning for different terms in one lesson: " + ", ".join(
                "{!r} (noteId {})".format(g["term"], g["id"]) for g in group))

    def _meaning_key(c):
        return normalize(parse_back(c["back"], c["term"], "vocabulary")[0].meaning)

    for i, a in enumerate(cards):
        for b in cards[i + 1:]:
            if a["diff"] != b["diff"]:
                continue
            exact = a["term"].lower() == b["term"].lower()
            near = (not a["diff"]) and a["vid"] and a["vid"] == b["vid"] and terms_match(a["term"], b["term"]) \
                and _meaning_key(a) == _meaning_key(b)  # plan (a verb) and planning (a noun) are two entries he taught
            if exact or near:
                problems.append("duplicate cards: noteId {} {!r} and noteId {} {!r}.".format(a["id"], a["term"], b["id"], b["term"]))

    for c in cards:
        words = c["term"].split()
        if c["diff"]:
            if compare_rows_without_gloss(c["back"]):  # block-layout cards have no gloss rows by design (cardedit.is_block_compare)
                problems.append("noteId {} {!r}: differences row(s) without an Arabic gloss.".format(c["id"], c["term"]))
                if c["vid"]:
                    fixable.add(c["vid"][4:])
            continue
        if len(words) >= 2 and c["term"].lower() not in _PARTICIPIAL_PHRASES:
            first, second = words[0].lower(), words[1].lower()
            inflected = first in IRREGULAR or (len(first) > 5 and first.endswith(("ed", "ing")))
            if inflected and second in _PARTICLES:
                problems.append("noteId {} {!r}: term starts with an inflected verb -- use the base form.".format(c["id"], c["term"]))
                if c["vid"]:
                    fixable.add(c["vid"][4:])
        if len(words) >= 3 and "vocab-example" not in c["back"]:
            warnings.append("noteId {} {!r}: expression without any example.".format(c["id"], c["term"]))
    return problems, warnings, fixable


def check_missing_audio(all_course_notes: list[dict]) -> list[str]:
    """Vocabulary/differences cards that were added WITHOUT audio: when the TTS service refuses
    (Microsoft's Edge TTS did, with a 403), push_new_items still adds the card. Fix with
    scripts/fill_missing_audio.py --apply (safe to repeat: it only touches cards still lacking audio)."""
    import fill_missing_audio

    problems = []
    for n in all_course_notes:
        m = fill_missing_audio.missing_audio(n)
        if m:
            what = (["the term"] if m["need_term"] else []) + (["{} example sentence(s)".format(len(m["examples"]))] if m["examples"] else [])
            problems.append("noteId {} {!r}: no audio for {}.".format(m["note_id"], m["term"], " and ".join(what)))
    return problems


def check_duplicate_audio() -> list[str]:
    """The same video's audio stored in more than one course folder: one copy is the mistake (a lesson
    triggered under the wrong course, say). Fix with scripts/dedupe_audio.py --apply -- it only removes a copy
    when an identical one stays, and sends it to the Recycle Bin."""
    import dedupe_audio

    return ["video {} has {} audio copies: {}.".format(v, len(ps), ", ".join(f"{q.parent.name}/{q.name}" for q in ps))
            for v, ps in dedupe_audio.stored_more_than_once().items()]


def check_rule_section_duplicates(all_course_notes: list[dict]) -> list[str]:
    """Rule cards where one lesson contributed the same content (same example sentences) more
    than once. The pipeline guards (anki.plan_rule_updates) should make this impossible; this
    is the independent safety net, reporting any that slips through. Fix with
    scripts/dedupe_rule_sections.py."""
    from flashcards import rule_sections

    problems = []
    for n in all_course_notes:
        if "rule" not in n.get("tags", []):
            continue
        refs = rule_sections.parse_sections(n["fields"]["Back"]["value"])
        for cluster in rule_sections.duplicate_clusters(refs):
            problems.append("noteId {} {!r}: {} sections of one lesson repeat the same examples -- run scripts/dedupe_rule_sections.py.".format(
                n["noteId"], n["fields"]["Front"]["value"].strip(), len(cluster)))
    return problems


_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_COULD_NOT_RUN = "Deck health check: could not run"   # its own toast and exit code 2: a crash must not pass for "issues found" (1)
_REPAIR_TIMEOUT_SECONDS = 1800   # fill_missing_audio pauses between TTS requests and audit_cards waits on the model


def _collect_course_notes() -> tuple[list[dict], dict[str, int]]:
    """Every note of every course deck, read from Anki now (the notes the course checks run on), and the count per deck."""
    notes: list[dict] = []
    counts: dict[str, int] = {}
    for course in COURSES.values():
        note_ids = _invoke("findNotes", query='deck:"{}"'.format(course.deck_name))
        infos = _invoke("notesInfo", notes=note_ids) if note_ids else []
        counts[course.deck_name] = len(infos)
        notes.extend(infos)
    return notes, counts


def _run_repair(script: str, *args: str) -> None:
    """Runs one repair script and prints the end of what it said. Each takes its own backup before it writes, so a bad repair is one
    restore away; a script that fails leaves its defect for the re-check to report."""
    exe = os.path.join(os.path.dirname(sys.executable), "python.exe")   # not pythonw: the script prints, so it needs a stdout
    if not os.path.exists(exe):
        exe = sys.executable
    print("  -> {} {}".format(script, " ".join(args)))
    try:
        proc = subprocess.run([exe, "-B", os.path.join(_ROOT, "scripts", script), *args], cwd=_ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=_REPAIR_TIMEOUT_SECONDS,
                              env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        print("     ! {} did not finish within {} minutes".format(script, _REPAIR_TIMEOUT_SECONDS // 60))
        return
    for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines()[-12:]:
        print("     " + line)
    if proc.returncode != 0:
        print("     ! {} exited with code {}".format(script, proc.returncode))


def _self_repair(all_course_notes: list[dict]) -> list[dict]:
    """Repairs what a script can repair, so the checks that follow report only what is left. Finding the defects is code and
    free; the model is asked only about the lessons that have one (auditing every lesson would cost a call each, against a daily
    quota of about twenty). Returns the course notes read again from Anki when anything ran."""
    repairs: list[tuple[str, ...]] = []
    if check_missing_audio(all_course_notes):
        repairs.append(("fill_missing_audio.py", "--apply"))
    if check_rule_section_duplicates(all_course_notes):
        repairs.append(("dedupe_rule_sections.py", "--apply"))
    if check_duplicate_audio():
        repairs.append(("dedupe_audio.py", "--apply"))
    if os.environ.get("GEMINI_API_KEY"):
        repairs += [("audit_cards.py", "--apply", "--lesson", vid) for vid in sorted(check_card_quality(all_course_notes)[2])]
    if not repairs:
        return all_course_notes
    print("\n[self-repair] fixing what a script can fix ...")
    for repair in repairs:
        _run_repair(*repair)
    return _collect_course_notes()[0]


def _run() -> int:
    notify = "--notify" in sys.argv[1:]

    try:
        # Launch Anki first if it is closed (same helper the pipeline uses), so a
        # scheduled run does not report a false "Anki unreachable" failure.
        ensure_anki_running()
    except AnkiConnectError as e:
        msg = str(e)
        print("X {}".format(msg))
        if notify:
            _send_result_notification(["Anki unreachable: " + msg], title=_COULD_NOT_RUN)
        return 2

    print("Collecting notes from all {} course decks ...".format(len(COURSES)))
    all_course_notes, per_deck_counts = _collect_course_notes()
    print("  {} notes total across: {}".format(
        sum(per_deck_counts.values()),
        ", ".join("{} ({})".format(d, c) for d, c in per_deck_counts.items()),
    ))

    print("Collecting notes from the WHOLE collection (for media checks) ...")
    all_note_ids = _invoke("findNotes", query="deck:*")
    all_notes_everywhere = _invoke("notesInfo", notes=all_note_ids) if all_note_ids else []
    print("  {} notes total in the collection.".format(len(all_notes_everywhere)))

    any_problems = False
    summary_lines = []

    print("\n[1/7] Compare-term consistency (Front 'X vs. Y' vs. its own Back) ...")
    compare_problems = check_compare_term_consistency(all_course_notes)
    if compare_problems:
        any_problems = True
        summary_lines.append("{} Front/Back mismatch(es)".format(len(compare_problems)))
        for p in compare_problems:
            print("  X {}".format(p))
    else:
        print("  OK All comparison cards' terms are present in their own Back field.")

    print("\n[2-3/7] Media file consistency ...")
    missing, orphan = check_media(all_notes_everywhere)
    if missing:
        any_problems = True
        summary_lines.append("{} missing media file(s)".format(len(missing)))
        print("  X {} referenced audio file(s) missing from collection.media:".format(len(missing)))
        for f in missing:
            print("      {}".format(f))
    else:
        print("  OK No missing referenced media files.")
    if orphan:
        # Information only: wiping or re-processing a lesson always leaves its audio behind (the pipeline never
        # reuses it), so it is not a card problem and must not turn the check red.
        print("  i {} audio file(s) in collection.media are not referenced by any note (left over from wiped or re-processed lessons; harmless to the cards, but they are synced to the phone):".format(len(orphan)))
        for f in orphan[:20]:
            print("      {}".format(f))
        if len(orphan) > 20:
            print("      ... and {} more".format(len(orphan) - 20))
    else:
        print("  OK No orphan audio files.")

    print("\n[4/7] Empty Back fields in course decks ...")
    empty_problems = check_empty_backs(all_course_notes)
    if empty_problems:
        any_problems = True
        summary_lines.append("{} empty Back field(s)".format(len(empty_problems)))
        for p in empty_problems:
            print("  X {}".format(p))
    else:
        print("  OK No empty Back fields.")

    print("\n[5/7] Card quality (duplicates, inflected terms, glosses, examples) ...")
    # Self-maintenance first: cards tagged meaning-unverified are repaired automatically (see
    # repair_existing_unverified.run); nothing here needs a human unless a card ends up in the
    # terminal state `meaning-needs-review`, which is reported below.
    if any("meaning-unverified" in n.get("tags", []) for n in all_course_notes) and os.environ.get("GEMINI_API_KEY"):
        print("\n[auto-repair] cards with an unverified meaning ...")
        try:
            import repair_existing_unverified as _rep
            _rep.run(apply=True, log=lambda m: print("  " + m))
            all_course_notes = _collect_course_notes()[0]
        except Exception as e:  # noqa: BLE001 - maintenance must never break the health check
            print("  ! auto-repair skipped: {}".format(e))
    try:
        all_course_notes = _self_repair(all_course_notes)
    except Exception as e:  # noqa: BLE001 - maintenance must never break the health check
        print("  ! self-repair skipped: {}".format(e))
    quality_problems, quality_warnings, _ = check_card_quality(all_course_notes)
    quality_problems += check_rule_section_duplicates(all_course_notes)
    needs_review = [n for n in all_course_notes if "meaning-needs-review" in n.get("tags", [])]
    if needs_review:
        from flashcards.termkey import plain_front as _pf
        any_problems = True
        summary_lines.append("{} card(s) whose meaning could not be checked against the lesson: {}".format(
            len(needs_review), ", ".join(_pf(n["fields"]["Front"]["value"]) for n in needs_review[:6])))
        print("  X cards tagged meaning-needs-review (no automatic way to confirm the instructor's wording): "
              + ", ".join(_pf(n["fields"]["Front"]["value"]) for n in needs_review))
    if quality_problems:
        any_problems = True
        summary_lines.append("{} card-quality issue(s) -- run scripts/audit_cards.py".format(len(quality_problems)))
        for p in quality_problems[:40]:
            print("  X {}".format(p))
        if len(quality_problems) > 40:
            print("  ... and {} more".format(len(quality_problems) - 40))
    else:
        print("  OK No duplicates, inflected verb terms or missing glosses.")
    if quality_warnings:
        print("  ! {} multi-word expression(s) have no example (informational):".format(len(quality_warnings)))
        for w in quality_warnings[:15]:
            print("      {}".format(w))

    print("\n[6/7] Cards added without audio (the TTS service refused at the time) ...")
    audio_problems = check_missing_audio(all_course_notes)
    if audio_problems:
        any_problems = True
        summary_lines.append("{} card(s) without audio -- run scripts/fill_missing_audio.py --apply".format(len(audio_problems)))
        for p in audio_problems[:40]:
            print("  X {}".format(p))
        if len(audio_problems) > 40:
            print("  ... and {} more".format(len(audio_problems) - 40))
    else:
        print("  OK Every vocabulary/differences card has its audio.")

    print("\n[7/7] Lesson audio stored more than once ...")
    dup_audio = check_duplicate_audio()
    if dup_audio:
        any_problems = True
        summary_lines.append("{} video(s) with duplicate audio -- run scripts/dedupe_audio.py --apply".format(len(dup_audio)))
        for d in dup_audio:
            print("  X {}".format(d))
    else:
        print("  OK Every video's audio is stored once.")

    # Not a failure (a wipe followed by a replay is a normal state) but a fact worth saying: the checks above pass vacuously on an empty
    # deck, so name the courses whose lessons are archived while their deck holds no cards. Derived from the archive on every run.
    for course in COURSES.values():
        archived = len(archive.list_lessons(course.id))
        if archived and not per_deck_counts.get(course.deck_name):
            print("  i {}: {} archived lesson(s) but the deck holds no cards -- a replay is pending (see: python -m flashcards.cli status {}).".format(
                course.id, archived, course.id))

    print()
    if any_problems:
        print("RESULT: issues found -- see above.")
        if notify:
            _send_result_notification(summary_lines)
        return 1

    print("RESULT: everything looks healthy.")
    return 0


def _send_result_notification(summary_lines: list[str], title: str = "Deck health check: issues found") -> None:
    # Imported lazily so a plain manual run (no --notify) never pays for
    # loading this module, and so a notification problem can never affect
    # the exit code check_health's caller relies on.
    from flashcards.notify import send_toast

    send_toast(
        title,
        "; ".join(summary_lines) if summary_lines else "See scripts/deck_health_check.py output.",
        ok=False,
    )


def main() -> int:
    # If Anki was closed and we had to launch it for the check, close it again
    # afterwards instead of leaving it open in the taskbar.
    we_launched_anki = not _is_anki_reachable()
    try:
        return _run()
    except Exception as e:   # not "issues found": its own exit code and toast, so the task shows it failed
        traceback.print_exc()
        if "--notify" in sys.argv[1:]:
            _send_result_notification(["{}: {}".format(type(e).__name__, e)], title=_COULD_NOT_RUN)
        return 2
    finally:
        if we_launched_anki:
            close_anki()


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("deck_health_check", main, enabled=True))
