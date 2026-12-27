"""Notes for a word that already has a card: a lesson that teaches a known word again adds its new note to that card.

Why it exists: the deck holds one card per word (push_new_items skips a front that already exists), so what a later
lesson says about the same word -- a prefix explained, a contrast drawn, a pronunciation point -- had no place to go and
was dropped together with the duplicate. Whether the new note tells the learner something the card does not already tell
is a semantic judgement, so a model makes it; the code only carries the note over, word for word, stamped with the lesson
that said it (data-vid, the way the sections of a rule card are).

Planned in PHASE 1 like the rule cards (read-only; a model call only when a known word brings a note) and written in
PHASE 2. A lesson adds a note to a card once: a card made from this lesson, or already holding its stamp, is left alone,
so running the lesson again changes nothing."""
from __future__ import annotations

import html
import json
import re
from typing import List

from pydantic import BaseModel, Field

from .languages import NOTE_LABEL, localize
from . import audit
from .anki import _invoke, _isolate_ltr_runs, _vid_from_tags
from .extractor import _get_models
from .gateway import make_client
from .single_extract import _call
from .termkey import plain_front

_LABEL = f'<div class="vocab-label rtl-label">{NOTE_LABEL}</div>'   # the label anki._format_back puts above a note
_TAIL = "</div></div>"   # the end of .vocab-back and of the rtl wrapper around it (anki._format_back, anki._rtl_wrap)
_TAG = re.compile(r"<[^>]+>")

SYSTEM = localize("""\
You are the editor of a vocabulary flashcard deck made from <<an {dialect}||a>> teacher's {target} lessons. A word that already has a card was taught again in a newer lesson, and that lesson's note for the word is given. You are shown, for each word, the text of its existing card and the new note.

For each item decide `adds`. It is true only when the new note tells the learner something the card does not already tell: an explanation, a rule, a contrast with another word, a pronunciation point, a restriction on how the word is used, a word family, or another meaning. It is false when the note only points to other lessons (seen before, coming later, explained soon), repeats what the card already says in other words, or is not about the word itself. When unsure, false.

You never write or change text: when you say true the code adds the note to the card exactly as it is given.
""")


class Verdict(BaseModel):
    id: str = Field(description="The id of the item, exactly as given.")
    adds: bool = Field(description="True only when the new note tells the learner something the card does not already tell.")


class Verdicts(BaseModel):
    verdicts: List[Verdict]


def _plain(back_html: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", back_html))).strip()


def _candidates(deck_name: str, items: list, vid: str) -> list[tuple]:
    """(item, note) for every word of the lesson that already has a card, brings a note, and whose card this lesson has not
    touched yet."""
    ids = _invoke("findNotes", query=f'deck:"{deck_name}"')
    cards: dict[str, dict] = {}
    for n in (_invoke("notesInfo", notes=ids) if ids else []):
        if n.get("fields"):                       # a stale id comes back as a bare stub without fields
            cards.setdefault(plain_front(n["fields"]["Front"]["value"]).lower(), n)
    found, seen = [], set()
    for it in items:
        key = it.term.strip().lower()
        card = cards.get(key)
        if it.category != "vocabulary" or not it.notes.strip() or card is None or key in seen:
            continue
        if f"vid_{vid}".lower() in {t.lower() for t in card["tags"]} or f'data-vid="{vid}"' in card["fields"]["Back"]["value"]:
            continue
        seen.add(key)
        found.append((it, card))
    return found


def plan_note_additions(course, deck_name: str, items: list, extra_tags: list[str] | None, log=print) -> list[dict]:
    """PHASE 1: decides, without writing anything to Anki, which known words get this lesson's note added to their card.
    Returns the operations for commit_note_additions(). Raises when a needed model call cannot be answered."""
    vid = _vid_from_tags(extra_tags)
    if not vid:
        return []
    found = _candidates(deck_name, items, vid)
    if not found:
        return []
    asked = [{"id": f"n{i}", "word": it.term, "card": _plain(card["fields"]["Back"]["value"]), "new_note": it.notes}
             for i, (it, card) in enumerate(found, 1)]
    model, res = _call(make_client(), _get_models(course), SYSTEM, Verdicts, json.dumps(asked, ensure_ascii=False, indent=1),
                       log, "note_merge")
    adds = {v.id.strip(): v.adds for v in res.verdicts}
    ops, plan = [], []
    for i, (it, card) in enumerate(found, 1):
        back = card["fields"]["Back"]["value"]
        add = bool(adds.get(f"n{i}", False))
        if add and not back.endswith(_TAIL):
            log(f"    \u26a0 Card '{it.term}' has a layout this step does not know: its note was not added.")
            add = False
        plan.append({"term": it.term, "note": it.notes, "adds": add})
        if add:
            note = f'<div class="vocab-note" data-vid="{vid}">{_isolate_ltr_runs(it.notes)}</div>'
            block = note if 'class="vocab-note"' in back else _LABEL + note
            ops.append({"note_id": card["noteId"], "term": it.term, "vid": vid, "back_html": back[:-len(_TAIL)] + block + _TAIL})
    audit.save("note_merge_plan", plan)
    log(f"  Known words re-taught with a note: {len(found)}; {len(ops)} add something the card lacks.")
    return ops


def commit_note_additions(ops: list[dict], log=print) -> int:
    """PHASE 2: writes what plan_note_additions decided. No model call, no decision. Returns how many cards changed."""
    if not ops:
        return 0
    audit.save("anki_note_additions_committed", ops)
    for op in ops:
        _invoke("updateNoteFields", note={"id": op["note_id"], "fields": {"Back": op["back_html"]}})
        log(f"  Added this lesson's note to the existing card '{op['term']}'.")
    return len(ops)
