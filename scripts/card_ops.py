"""
The two guarded Anki write primitives the card-editing scripts share.

  apply_gloss   set one card's meaning (rebuilt from its parts; refused unless the rebuild reproduces the card
                byte for byte and reads back with the new meaning; the review flags are cleared)
  apply_delete  remove a card -- but a card with review history is only SUSPENDED and tagged `not-in-lesson`
                (reversible; the person's study history is never destroyed behind their back) unless told to

Used by scripts/apply_meaning_fixes.py and scripts/apply_card_actions.py, which decide WHAT to change.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from flashcards.anki import _invoke  # noqa: E402
from flashcards.audio_audit import _clean  # noqa: E402
from flashcards.cardedit import parse_back, render, roundtrip_ok  # noqa: E402

REVIEW_FLAGS = ("meaning-needs-review", "meaning-unverified")
NOT_IN_LESSON = "not-in-lesson"  # tag on a card whose term the teacher never said and that could not be deleted


def apply_gloss(action: dict) -> str:
    """Set the meaning of one card to the teacher's gloss. Returns "done" or why it was skipped."""
    note = _invoke("notesInfo", notes=[action["note_id"]])[0]
    back, term = note["fields"]["Back"]["value"], _clean(note["fields"]["Front"]["value"])
    if not roundtrip_ok(back, term, "vocabulary"):
        return "skipped: rebuilding this card from its parts does not reproduce it, so it is not safe to overwrite"
    item, example_tag, teacher_tags = parse_back(back, term, "vocabulary")
    item.meaning = action["new"]
    new_back = render(item, example_tag, teacher_tags)
    if parse_back(new_back, term, "vocabulary")[0].meaning != action["new"]:
        return "skipped: the rebuilt card does not read back with the new meaning"
    _invoke("updateNoteFields", note={"id": action["note_id"], "fields": {"Back": new_back}})
    flags = [t for t in REVIEW_FLAGS if t in note["tags"]]
    if flags:
        _invoke("removeTags", notes=[action["note_id"]], tags=" ".join(flags))
    return "done"


def apply_delete(action: dict, delete_reviewed: bool = False) -> str:
    cards = _invoke("findCards", query=f"nid:{action['note_id']}")
    reviewed = [c for c in (_invoke("cardsInfo", cards=cards) if cards else []) if c.get("reps", 0) > 0]
    if reviewed and not delete_reviewed:
        _invoke("suspend", cards=cards)
        _invoke("addTags", notes=[action["note_id"]], tags=NOT_IN_LESSON)
        return "suspended + tagged not-in-lesson (it has review history, so it was not deleted)"
    _invoke("deleteNotes", notes=[action["note_id"]])
    return "done"
