"""`python -m flashcards.cli status [course_id]` -- a read-only picture of where a course stands, DERIVED every time from the
sources of truth (the lesson archive, Anki, the model cool-down file, the listener port). Nothing is stored and nothing is
changed, so it can never disagree with reality or go stale -- the same rule as the rest of the pipeline.

It answers: which archived lessons have cards in Anki and which are still waiting to be (re)played, how many transcripts
the next replay would have to redo first (made with an older transcription prompt/settings), whether the Gemini quota is
open, and whether the listener answers.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from . import archive, incomplete, lesson_audio, listener_guard, models
from .anki import AnkiConnectError, _invoke
from .courses import CourseProfile


@dataclass(frozen=True)
class LessonStatus:
    no: int
    cycle: int
    video_id: str
    title: str
    transcript: str        # "current" | "stale" | "no audio" | "n/a" (captions courses keep no transcript to redo)
    cards: int | None      # notes in Anki carrying this lesson's vid_ tag; None = Anki could not be asked


def lesson_rows(course: CourseProfile, count_cards) -> list[LessonStatus]:
    """One row per archived lesson in course order. `count_cards(video_id)` -> int | None (a function, so tests need no Anki)."""
    rows = []
    for no, rec in enumerate(archive.ordered_lessons(course.id), start=1):
        if course.input_mode != "audio_transcript":
            transcript = "n/a"
        elif lesson_audio.find_archived_audio(rec.video_id, course.id) is None:
            transcript = "no audio"
        else:
            transcript = "current" if lesson_audio.is_current(rec) else "stale"
        rows.append(LessonStatus(no, archive.cycle_of(no), rec.video_id, rec.title, transcript, count_cards(rec.video_id)))
    return rows


def anki_card_counter(course: CourseProfile):
    """A count_cards function backed by AnkiConnect; it answers None for every lesson once Anki turns out to be unreachable."""
    state = {"down": False}

    def count(video_id: str):
        if state["down"]:
            return None
        try:
            return len(_invoke("findNotes", query=f'deck:"{course.deck_name}" tag:vid_{video_id}'))
        except AnkiConnectError:
            state["down"] = True
            return None

    return count


def quota_line(chain_all: list[str], chain_open: list[str], wait_seconds: float) -> str:
    if len(chain_open) == len(chain_all):
        return f"open on every model ({', '.join(chain_all)})"
    if chain_open:
        closed = [m for m in chain_all if m not in chain_open]
        return f"open: {', '.join(chain_open)} | closed: {', '.join(closed)}"
    when = time.strftime("%H:%M", time.localtime(time.time() + wait_seconds))
    return f"CLOSED on every model and key -- the first one reopens in {int(wait_seconds // 3600)}h{int(wait_seconds % 3600 // 60):02d}m (about {when})"


def render(course: CourseProfile, rows: list[LessonStatus], quota: str, listener_up: bool, incomplete_markers: list | None = None) -> str:
    anki_known = all(r.cards is not None for r in rows) if rows else True
    done = [r for r in rows if r.cards]
    pending = [r for r in rows if r.cards == 0]
    stale = [r for r in rows if r.transcript == "stale"]
    lines = [f"Course {course.id}  (deck {course.deck_name})", f"  Archived lessons: {len(rows)}"]
    if anki_known:
        lines.append(f"  With cards in Anki: {len(done)}   waiting to be played: {len(pending)}   cards in total: {sum(r.cards or 0 for r in rows)}")
        if rows and not done:
            lines.append("  -> the deck holds none of them: a replay of every lesson in order is pending.")
    else:
        lines.append("  Anki did not answer, so card counts are unknown (open Anki to see them).")
    if course.input_mode == "audio_transcript":
        lines.append(f"  Transcripts made with the current prompt/settings: {sum(r.transcript == 'current' for r in rows)}   "
                     f"to be redone first: {len(stale)}   audio missing: {sum(r.transcript == 'no audio' for r in rows)}")
    lines += [f"  Gemini quota: {quota}", f"  Listener: {'answers' if listener_up else 'DOES NOT ANSWER'}"]
    if incomplete_markers:
        lines.append(f"  Incomplete lessons (taught words still without a card): {len(incomplete_markers)}")
        lines += [f"    {incomplete.describe(m)}" for m in incomplete_markers]
    if pending:
        lines.append("  Next to play: " + ", ".join(f"#{r.no} {r.video_id}" for r in pending[:6]) + (" ..." if len(pending) > 6 else ""))
    return "\n".join(lines)


def text(course: CourseProfile) -> str:
    """The whole picture as plain text, derived on the spot (the terminal command and the web page print exactly this)."""
    rows = lesson_rows(course, anki_card_counter(course))
    chain_all, chain_open = models.get_chain(course.gemini_models, skip_cooling=False), models.get_chain(course.gemini_models)
    wait = models.seconds_until_open(chain_all)
    return render(course, rows, quota_line(chain_all, [m for m in chain_all if m in chain_open] if wait == 0 else [], wait),
                  listener_guard.port_answers(), incomplete.all_markers(course.id))


def show(course: CourseProfile, log=print) -> int:
    log(text(course))
    return 0


def page(course: CourseProfile) -> str:
    """The same text as a small web page (http://127.0.0.1:<listener port>/status): read-only, reloads itself every 30 seconds, and
    -- like the text -- is derived anew on every load, so it can never be stale or disagree with the archive and Anki."""
    import html
    return ("<!doctype html><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            "<meta name=\"color-scheme\" content=\"light dark\"><meta http-equiv=\"refresh\" content=\"30\"><title>Flashcards status</title>"
            "<body style=\"font:14px/1.5 ui-monospace,Consolas,monospace;padding:1rem;max-width:60rem;margin:auto\">"
            f"<pre style=\"white-space:pre-wrap\">{html.escape(text(course))}</pre><p>Read-only. Reloads every 30 seconds.</p></body>")
