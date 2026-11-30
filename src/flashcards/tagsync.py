"""Keeps every card's lesson / cycle tags equal to what the archive says now.

A card's identity is the lesson it came from: the `vid_<video id>` tag on a vocabulary / story / differences card, the
`data-vid` stamp on each section of a (cumulative) rule card. `lesson_NN` and `cycle_NN` are only a view of that identity:
the lesson's rank by upload date in the archive, and the cycle size. Both move -- an older lesson gets archived later,
CYCLE_SIZE changes -- so they are re-derived after every push (and by `python -m flashcards.cli retag`) instead of
trusting what a card was given when it was made. A card that names no lesson is left exactly as it is.
"""
from __future__ import annotations

import re

from . import archive
from .anki import _invoke, _parse_section_vids

_VID = re.compile(r"vid_(.+)")
_NUMBERING = re.compile(r"(?:lesson|cycle)_\d+")


def _lessons_of(note: dict, is_rule: bool) -> list[str]:
    if is_rule:
        found = [v for v in _parse_section_vids(note["fields"]["Back"]["value"]) if v]
    else:
        found = [m.group(1) for t in note["tags"] if (m := _VID.fullmatch(t))]
    return list(dict.fromkeys(found))


def plan_lesson_tags(course) -> list[dict]:
    """One entry per note whose tags differ from what its lessons imply: {noteId, add, remove}. On a rule card the vid_
    tags follow its sections too; on any other card the vid_ tag is what says where it came from and is never touched."""
    numbers = archive.lesson_numbers(course.id)
    rules_deck = f"{course.deck_name}::Rules"
    plan = []
    for query, is_rule in ((f'"deck:{rules_deck}"', True), (f'"deck:{course.deck_name}" -"deck:{rules_deck}"', False)):
        ids = _invoke("findNotes", query=query)
        for note in (_invoke("notesInfo", notes=ids) if ids else []):
            lessons = _lessons_of(note, is_rule)
            if not lessons:
                continue
            desired = set()
            for vid in lessons:
                if is_rule:
                    desired.add(f"vid_{vid}")
                if vid in numbers:
                    lesson_no, cycle_no = numbers[vid]
                    desired |= {f"lesson_{lesson_no:02d}", f"cycle_{cycle_no:02d}"}
            current = {t for t in note["tags"] if _NUMBERING.fullmatch(t) or (is_rule and _VID.fullmatch(t))}
            have, want = {t.lower() for t in current}, {t.lower() for t in desired}  # Anki tags ignore case
            add = sorted(t for t in desired if t.lower() not in have)
            remove = sorted(t for t in current if t.lower() not in want)
            if add or remove:
                plan.append({"noteId": note["noteId"], "add": add, "remove": remove})
    return plan


def sync_lesson_tags(course, log=print) -> int:
    """Brings the tags in line with the archive and returns how many cards changed. Tags are a view of the cards, not what
    they are made of, so a failure here is logged and never stops the run (the next call finishes the job)."""
    try:
        plan = plan_lesson_tags(course)
        for p in plan:
            if p["remove"]:
                _invoke("removeTags", notes=[p["noteId"]], tags=" ".join(p["remove"]))
            if p["add"]:
                _invoke("addTags", notes=[p["noteId"]], tags=" ".join(p["add"]))
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ Could not refresh the lesson tags, continuing without it: {e}")
        return 0
    if plan:
        log(f"  Lesson/cycle tags refreshed on {len(plan)} card(s): the numbering moved.")
    return len(plan)