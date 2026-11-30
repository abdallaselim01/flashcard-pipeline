"""Arabic recheck: the Arabic check (arabic_check.py) run by hand on the cards a lesson made BEFORE that check existed.

It reads the cards of ONE lesson straight from Anki (the deck is the truth) against that lesson's saved transcript, and
carries out the corrections with the same narrow edits as the check: an Arabic word replaced by another, never inside a
tag, never English text. A rule card is cumulative, so only the sections this lesson stamped (data-vid) are read and
changed. Dry run by default: it shows what it would change. With apply it backs the collection up first and writes; the
caller syncs. The model's answer is cached, so a dry run and the apply after it cost one call, and running it again on a
corrected deck changes nothing."""
from __future__ import annotations

import json
import re

from . import archive
from .anki import _invoke, backup_collection
from .arabic_check import SYSTEM, Fix, Review, replace_word, shape_problem
from .extractor import _get_models
from .gateway import make_client
from .note_merge import _plain
from .rule_sections import split_section_spans
from .single_extract import _call
from .termkey import plain_front

_MEANING = re.compile(r'(<div class="vocab-meaning"[^>]*>)(.*?)(</div>)', re.S)
_NOTE = re.compile(r'<div class="vocab-note"[^>]*>(.*?)</div>', re.S)
_TAGS = re.compile(r"(<[^>]+>)")


def _kind(back: str) -> str:
    if 'class="vocab-meaning"' in back:
        return "word"
    return "rule" if 'class="rule-section"' in back else "comparison"


def _payload(cid: str, kind: str, front: str, back: str, vid: str) -> dict | None:
    """What the model is shown of a card (the same shape as the check gives it), or None when this lesson put nothing in it."""
    if kind == "word":
        meaning = _MEANING.search(back)
        return {"id": cid, "kind": "word", "term": plain_front(front), "meaning": _plain(meaning.group(2)) if meaning else "",
                "note": " ".join(_plain(n) for n in _NOTE.findall(back))}
    if kind == "rule":
        text = " ".join(_plain(back[s:e]) for v, s, e in split_section_spans(back) if v == vid)
        return {"id": cid, "kind": "rule", "text": text} if text else None
    return {"id": cid, "kind": "comparison", "words": plain_front(front), "text": _plain(back)}


def _in_text(html_text: str, fix: Fix) -> tuple[str, int]:
    """The correction carried out on the TEXT of a piece of HTML: never inside a tag."""
    parts, count = _TAGS.split(html_text), 0
    for i in range(0, len(parts), 2):
        parts[i], n = replace_word(parts[i], fix.wrong, fix.right)
        count += n
    return "".join(parts), count


def _rewrite(back: str, kind: str, fix: Fix, vid: str) -> tuple[str, int]:
    """The Back with the correction carried out where this kind of correction may change it, and how many places changed."""
    if fix.kind == "base_form":                      # the meaning of a word card only
        meaning = _MEANING.search(back) if kind == "word" else None
        if not meaning:
            return back, 0
        text, n = _in_text(meaning.group(2), fix)
        return back[:meaning.start(2)] + text + back[meaning.end(2):], n
    if kind == "rule":                               # only the sections this lesson wrote
        count = 0
        for v, start, end in reversed(split_section_spans(back)):
            if v == vid:
                text, n = _in_text(back[start:end], fix)
                back, count = back[:start] + text + back[end:], count + n
        return back, count
    return _in_text(back, fix)


def recheck_lesson(course, lesson_no: int, apply: bool = False, log=print) -> list[dict]:
    """Reads lesson `lesson_no` (1-based, course order) against its saved transcript and, with apply, corrects the cards.
    Returns one record per correction the model named, applied or refused. Raises when no model can answer."""
    lessons = archive.ordered_lessons(course.id)
    if not 1 <= lesson_no <= len(lessons):
        raise ValueError(f"lesson {lesson_no}: the archive holds {len(lessons)} lesson(s)")
    lesson = lessons[lesson_no - 1]
    if not lesson.transcript_text:
        raise ValueError(f"lesson {lesson_no} ({lesson.video_id}) has no saved transcript")
    vid = lesson.video_id
    ids = _invoke("findNotes", query=f'deck:"{course.deck_name}" tag:vid_{vid}')
    cards, shown = {}, []
    for n in (_invoke("notesInfo", notes=ids) if ids else []):
        if not n.get("fields") or "story" in n["tags"]:           # a stale id is a bare stub; the story is English only
            continue
        front, back = n["fields"]["Front"]["value"], n["fields"]["Back"]["value"]
        kind = _kind(back)
        card = _payload(f"n{len(cards) + 1}", kind, front, back, vid)
        if card:
            cards[card["id"]] = (kind, n)
            shown.append(card)
    lines = [x for x in lesson.transcript_text.split("\n") if x.strip()]
    text = "TRANSCRIPT:\n" + "\n".join(lines) + "\n\nCARDS:\n" + json.dumps(shown, ensure_ascii=False, indent=1)
    _model, res = _call(make_client(), _get_models(course), SYSTEM, Review, text, log, f"arabic_recheck_{lesson_no}")
    records, changes = [], {}
    for fix in res.fixes:
        entry = cards.get(fix.card.strip())
        problem = "no such card" if entry is None else shape_problem(fix)
        if not problem:
            kind, note = entry
            new, count = _rewrite(changes.get(note["noteId"], note["fields"]["Back"]["value"]), kind, fix, vid)
            if count:
                changes[note["noteId"]] = new
            else:
                problem = "the word is not where this kind of correction may change it"
        label = plain_front(entry[1]["fields"]["Front"]["value"]) if entry else fix.card
        records.append({"card": label, "kind": fix.kind, "wrong": fix.wrong, "right": fix.right, "why": fix.why,
                        "applied": not problem, "refused": problem})
        verb = "fixed" if not problem else f"\u26a0 refused ({problem})"
        log(f"  Lesson {lesson_no} {label!r}: {verb}: {fix.wrong!r} -> {fix.right!r} [{fix.kind}] ({fix.why})")
    log(f"  Lesson {lesson_no}: {len(shown)} card(s) read, {len(changes)} card(s) to change.")
    if not apply:
        log("  Dry run: nothing was written (add --apply to write it).")
        return records
    if changes:
        if not backup_collection("arabic_recheck", log=log):
            raise RuntimeError("the Anki backup failed: nothing was written")
        for note_id, back in changes.items():
            _invoke("updateNoteFields", note={"id": note_id, "fields": {"Back": back}})
        log(f"  Wrote {len(changes)} card(s).")
    return records
