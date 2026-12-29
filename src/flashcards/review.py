"""
Cycle review (day 7): once every CYCLE_SIZE lessons (see
archive.py) have been pushed, the teacher's method calls for a dedicated
review session before starting the next cycle -- re-read that cycle's
stories, revisit its grammar points, and write your own sentences using
its most-forgotten words. This module builds that session as a single
offline HTML file (reusing the exact same CSS as the Anki cards, via
anki._NOTE_TYPE_CSS, so it looks/feels like a natural extension of the
deck rather than a separate tool) and fires a desktop notification when
it's ready.

Vocabulary review happens INLINE, hover-to-reveal, in two places:
- each cycle word that appears in its lesson's story text gets wrapped
  right where it occurs (_highlight_terms_in_story), so recall stays tied
  to context the way the teacher's method describes;
- a word that ISN'T found verbatim in its story (inflected differently, or
  a "term vs. term" differences card whose parts don't appear as a single
  token) still gets the same hover-tooltip treatment as a small chip right
  under that story (_leftover_terms_html), instead of a separate
  click-to-expand glossary section -- so the interaction is identical
  everywhere: point at the word, see the meaning, nothing to click or
  scroll to.

Tooltip positioning (_PAGE_SCRIPT's positionTip): centered above the word
by default, then nudged sideways in JS if that would clip it against the
browser window's left/right edge. The story/rule cards used to also clip
tooltips against their OWN rounded-corner box (overflow:hidden meant for
the box itself, catching the tooltip as collateral damage); that box no
longer clips its children, so only the actual window edges matter now.

The writing task's "Check" button (phase 3) calls the local listener's
POST /correct (listener.py, port 8934) -- the listener is already running
in the background at all times, so the review page needs no server of its
own, just a local fetch() from the opened HTML file.

Entry point used by the pipeline (fully automatic, non-fatal on any
error -- a review sheet failing to build must never affect that lesson's
own cards): maybe_generate_cycle_review(course, video_id, log).

Entry point for manually (re)generating a past cycle's sheet, e.g. to
backfill cycles that existed before this feature: generate_cycle_review(
course, cycle_no, log) directly, or `python -m flashcards.cli review
<cycle_no> [course_id]`.
"""
from __future__ import annotations

import html as html_mod
import json
import re
from datetime import datetime
from pathlib import Path

from .languages import DIR, START
from . import archive
from .anki import _invoke, _NOTE_TYPE_CSS
from . import review_practice, review_state, review_token, rule_sections
from .review_state import DEFAULT_ROOT

REVIEWS_DIR = DEFAULT_ROOT

# How many of the cycle's most-forgotten words to hand back for the writing
# task -- the teacher's "12 +/- 2" magic-number rule from the video (see
# /areas/english-flashcard-pipeline.md), reused here since it's the same
# underlying memory-load reasoning, not just a vocabulary-review-batch size.
_WRITING_TASK_WORDS = 12

# The listener (listener.py) always runs on this port in the background --
# it's what the bookmarklet already talks to, so the review page's
# "Check" button reuses it rather than needing a server of its own.
from .config import LISTENER_PORT as _LISTENER_PORT  # noqa: E402  (the one definition of the listener port)


def _review_path(course_id: str, cycle_no: int) -> Path:
    return REVIEWS_DIR / course_id / f"cycle_{cycle_no:02d}.html"


def _cycle_first_word_ts(course, cycle_no: int) -> float | None:
    """When the cycle's oldest word card was created in Anki (a note id is its creation time in
    milliseconds), or None if the cycle has no word cards there."""
    ids = _invoke("findNotes", query=f'"deck:{course.deck_name}::Vocabulary" tag:cycle_{cycle_no:02d}')
    return min(ids) / 1000 if ids else None


def cycle_completed_by(course, video_id: str) -> int | None:
    """If pushing this lesson's cards just completed a cycle (it's the
    CYCLE_SIZE-th lesson of that cycle) AND that cycle has no review sheet built from its
    current cards yet, returns the cycle number. Otherwise None.

    The sheet is a view derived from Anki, so a file that merely exists proves nothing: it is
    current only if it was written after the cycle's oldest word card was created. An older one was
    built from cards that no longer exist (the deck was wiped and the lessons are being replayed),
    so the cycle counts as newly completed."""
    pos = archive.lesson_position(course.id, video_id)
    if not pos:
        return None
    lesson_no, cycle_no = pos
    if not archive.ends_cycle(lesson_no):
        return None
    path = _review_path(course.id, cycle_no)
    first_ts = _cycle_first_word_ts(course, cycle_no)
    if path.exists() and (first_ts is None or path.stat().st_mtime >= first_ts):
        return None
    return cycle_no


def _notes_for_tag(deck: str, tag: str) -> list[dict]:
    ids = _invoke("findNotes", query=f'"deck:{deck}" tag:{tag}')
    return _invoke("notesInfo", notes=ids) if ids else []


def _lesson_no_of(note: dict) -> int:
    for t in note["tags"]:
        if t.startswith("lesson_"):
            return int(t[len("lesson_"):])
    return 999  # a note with no lesson tag sorts last


def _cycle_lapse_ranked_words(deck: str, tag: str) -> list[dict]:
    """Vocabulary/differences notes in this cycle, ranked by how badly the
    learner has been forgetting them (Anki's own `lapses` counter -- how
    many times a card was marked "Again" after having been learned), most-
    forgotten first, then by shortest current interval as a tiebreak (a
    card Anki hasn't yet trusted with a long gap is one it's less sure is
    "stuck")."""
    card_ids = _invoke("findCards", query=f'"deck:{deck}" tag:{tag}')
    if not card_ids:
        return []
    cards = _invoke("cardsInfo", cards=card_ids)
    notes = {n["noteId"]: n for n in _invoke("notesInfo", notes=list({c["note"] for c in cards}))}
    ranked = sorted(cards, key=lambda c: (-c.get("lapses", 0), c.get("interval", 0)))
    out, seen = [], set()
    for c in ranked:
        n = notes.get(c["note"])
        if n and n["noteId"] not in seen:
            seen.add(n["noteId"])
            out.append(n)
    return out


def _esc(s: str) -> str:
    return html_mod.escape(s or "", quote=False)


def _esc_mixed(s: str) -> str:
    """Like _esc, for text that is Arabic with English inside (meanings, feedback): each English
    phrase becomes one left-to-right unit so formulas like "had + been + v-ing" are not reversed."""
    from .anki import _isolate_ltr_runs

    return _isolate_ltr_runs(_esc(s))


_SOUND_TAG = re.compile(r"\[sound:[^\]]*\]")
_AUDIO_EL = re.compile(r"<audio\b[^>]*>.*?</audio>", re.S)
_TAG_STRIP = re.compile(r"<[^>]+>")
_TAG_SPLIT = re.compile(r"(<[^>]+>)")
_WS = re.compile(r"\s+")
_MEANING_DIV = re.compile(r'<div class="vocab-meaning">(.*?)</div>', re.S)
_COMPARE_ROW = re.compile(
    r'<span class="vocab-compare-term">(.*?)</span>\s*'
    r'<span class="vocab-compare-def">(.*?)</span></div>'
    r'(?=\s*<div class="vocab-compare-row"|\s*<div class="vocab-(?:note|example|meaning)|\s*</div>|\s*$)',
    re.S,
)


def _no_audio(s: str) -> str:
    """Strips [sound:...] tags and <audio> players from card HTML before it
    goes into the review page. The referenced media files live in Anki's
    own collection.media folder, not next to this standalone HTML file, so
    an <audio src="..."> here would just be a broken/silent control -- and
    a literal "[sound:xyz.mp3]" left in a Front field reads as noise (Anki's
    own webview normally hides/renders that syntax itself, a plain browser
    does not). Listening still happens in Anki; this page is for reading/
    writing review."""
    return _AUDIO_EL.sub("", _SOUND_TAG.sub("", s or "")).strip()


def _plain_term(front_html: str) -> str:
    """Front field -> plain text term, for embedding in the page's JS (the
    writing-task word list sent to /correct) rather than in visible HTML."""
    return _TAG_STRIP.sub("", _no_audio(front_html)).strip()


def _quick_meaning(back_html: str) -> str | None:
    """Short display meaning for an inline reveal tooltip -- just the
    Arabic vocab-meaning line, not the full card back (notes/examples stay
    in Anki; a hover/tap tip is for a quick "oh right, that's what it
    means", not a second card). Returns None for cards without that class
    (e.g. differences/"term vs. term" cards)."""
    m = _MEANING_DIV.search(back_html)
    return _TAG_STRIP.sub("", m.group(1)).strip() if m else None


def _fallback_meaning(back_html: str) -> str:
    """Best-effort meaning text for a card with no .vocab-meaning div. A
    differences/"term vs. term" card's back is a compare table instead
    (anki.py: one <div class="vocab-compare-row"> per side, each holding a
    vocab-compare-term + vocab-compare-def span) -- pull out each side as
    its own "term: definition" line, newline-separated, so the tooltip
    shows a clean short list instead of every row's text run together on
    one line. `\\n` here is later turned into a <br> by the caller, AFTER
    HTML-escaping, so raw text is fine to return as-is. Falls back to a
    single flattened line only if the back doesn't match that structure at
    all (shouldn't normally happen for a leftover cycle word)."""
    rows = _COMPARE_ROW.findall(back_html)
    if rows:
        lines = []
        for term, definition in rows:
            t = _TAG_STRIP.sub("", term).strip()
            d = _TAG_STRIP.sub("", definition).strip()
            lines.append(f"{t}: {d}" if d else t)
        return "\n".join(lines)
    return _WS.sub(" ", _TAG_STRIP.sub(" ", _no_audio(back_html))).strip()


def _highlight_terms_in_story(story_html: str, vocab_notes: list[dict]) -> tuple[str, list[dict]]:
    """Wraps each vocab term that appears verbatim in the story text with a
    hover-to-reveal span (see _PAGE_CSS's '.gw'/'.gw-tip' and _PAGE_SCRIPT's
    tap fallback), right where the word occurs -- so the learner reads the
    story and, when they forget a word, just points at it in place instead
    of hunting a separate glossary. Returns (updated_html, unmatched_notes)
    -- unmatched_notes is whatever couldn't be found as a literal token
    (differences cards, inflected forms, etc.) so the caller can still
    surface them somehow."""
    candidates = []
    for n in vocab_notes:
        meaning = _quick_meaning(n["fields"]["Back"]["value"])
        term = _plain_term(n["fields"]["Front"]["value"])
        if meaning and term:
            candidates.append((term, meaning))
    # Longest term first so e.g. "get up" is tried before "get" would
    # otherwise grab part of it.
    candidates.sort(key=lambda tc: -len(tc[0]))

    tokens = _TAG_SPLIT.split(story_html)
    matched_terms = set()
    for term, meaning in candidates:
        pattern = re.compile(
            r"(?<![A-Za-z])" + r"\s+".join(re.escape(w) for w in term.split()) + r"(?![A-Za-z])",
            re.IGNORECASE,
        )
        for i, tok in enumerate(tokens):
            if tok.startswith("<"):
                continue
            m = pattern.search(tok)
            if not m:
                continue
            start, end = m.span()
            original = tok[start:end]
            replacement = (
                f'<span class="gw">{_esc(original)}'
                f'<span class="gw-tip">{_esc_mixed(meaning)}</span></span>'
            )
            tokens[i] = tok[:start] + replacement + tok[end:]
            matched_terms.add(term.lower())
            break  # only the first occurrence -- enough for a recall cue
    unmatched = [
        n for n in vocab_notes
        if _plain_term(n["fields"]["Front"]["value"]).lower() not in matched_terms
    ]
    return "".join(tokens), unmatched


def _leftover_terms_html(notes: list[dict]) -> str:
    """Chip list for cycle words that couldn't be highlighted inline inside
    the story (see _highlight_terms_in_story) -- kept, not dropped, since
    they're still material the learner is meant to review. Same hover-to-
    reveal interaction as the in-story words (a "gw" span, just standalone
    rather than embedded in running text) so there's nothing to click or
    expand here either -- point at the chip, see the meaning."""
    if not notes:
        return ""
    chips = []
    for n in notes:
        term = _no_audio(n["fields"]["Front"]["value"])
        back = n["fields"]["Back"]["value"]
        meaning = _quick_meaning(back) or _fallback_meaning(back)
        # Escape first, THEN turn any newline from a multi-row differences
        # card (see _fallback_meaning) into a real line break -- doing it
        # in this order means the escaping step can't touch the <br> itself.
        meaning_html = _esc_mixed(meaning).replace("\n", "<br>")
        chips.append(
            f'<span class="gw gw-chip">{_esc(term)}<span class="gw-tip">{meaning_html}</span></span>'
        )
    return f'<p class="review-leftover-label">Lesson words not found verbatim in the story:</p><div class="review-word-list">{"".join(chips)}</div>'


def _story_section(course, cycle_no: int) -> str:
    stories = _notes_for_tag(f"{course.deck_name}::Stories", f"cycle_{cycle_no:02d}")
    stories.sort(key=_lesson_no_of)
    if not stories:
        return '<p class="review-empty">No stories for this cycle.</p>'
    blocks = []
    for story in stories:
        lesson_no = _lesson_no_of(story)
        front = _no_audio(story["fields"]["Front"]["value"])
        back = _no_audio(story["fields"]["Back"]["value"])
        lesson_vocab = _notes_for_tag(f"{course.deck_name}::Vocabulary", f"lesson_{lesson_no:02d}") if lesson_no != 999 else []
        back, unmatched = _highlight_terms_in_story(back, lesson_vocab)
        blocks.append(
            f'<details class="review-story" open><summary>{_esc(front)}</summary>{back}{_leftover_terms_html(unmatched)}</details>'
        )
    return "".join(blocks)


_RULE_BODY_OPEN = f'<div dir="{DIR}" style="unicode-bidi:isolate;">'


def _split_rule_sections(back_html: str) -> list[tuple[str | None, str]]:
    """(source video id or None, section_html) for each top-level `.rule-section` in
    a rule card's Back. Sections are nested <div>s, so the end of each is found by
    counting div depth rather than with a non-greedy regex (rule_sections.py owns the parser,
    shared with the pipeline, the dedupe script and the health check)."""
    return rule_sections.split_sections(back_html)


def _cycle_rule_cards(course, cycle_no: int) -> list[dict]:
    """Rule cards that have something to review in this cycle, as
    [{"front": card title, "sections": [(lesson_no | None, section_html)], "body": html to show}].

    Rule cards are cumulative (one card per parent rule, a section appended per lesson that
    taught another part of it), so reviewing "this cycle's rules" means showing only the
    SECTIONS taught in this cycle's lessons, not each touched card in full. Each section
    carries the video id of the lesson that contributed it (anki._render_rule_sections); it is
    resolved to a lesson number here, at generation time, because numbers are just
    rank-by-upload-date among archived lessons and shift when an older lesson is archived
    later -- ids never do.

    A card with no attributed section at all (older than that stamp, never backfilled) can't be
    split: it is shown whole, in the cycles it is tagged with. In a card with some attributed
    sections, an unattributed one is assumed to belong to the card's first tagged cycle."""
    lesson_no = {l.video_id: i for i, l in enumerate(archive.ordered_lessons(course.id), 1)}
    cycle_span = archive.cycle_lessons(cycle_no)
    lo, hi = cycle_span[0], cycle_span[-1]
    cycle_tag = f"cycle_{cycle_no:02d}"
    note_ids = _invoke("findNotes", query=f'"deck:{course.deck_name}::Rules"')
    notes = _invoke("notesInfo", notes=note_ids) if note_ids else []
    notes.sort(key=lambda n: n["noteId"])
    cards = []
    for n in notes:
        front = _no_audio(n["fields"]["Front"]["value"])
        back = _no_audio(n["fields"]["Back"]["value"])
        sections = _split_rule_sections(back)
        if sections and any(vid is not None for vid, _ in sections):
            cycles = [int(t[len("cycle_"):]) for t in n["tags"] if t.startswith("cycle_") and t[len("cycle_"):].isdigit()]
            first_cycle = min(cycles) if cycles else cycle_no
            keep = [
                (lesson_no.get(vid), html) for vid, html in sections
                if (vid is not None and lo <= lesson_no.get(vid, -1) <= hi)
                or (vid is None and first_cycle == cycle_no)
            ]
            if not keep:
                continue
            body = _RULE_BODY_OPEN + "".join(html for _, html in keep) + "</div>"
        else:
            if cycle_tag not in n["tags"]:
                continue
            keep = [(None, html) for _, html in sections]
            body = back
        cards.append({"front": front, "sections": keep, "body": body})
    return cards


def _rules_section(course, cycle_no: int, cards: list[dict] | None = None) -> str:
    if cards is None:
        cards = _cycle_rule_cards(course, cycle_no)
    if not cards:
        return '<p class="review-empty">No new rules were recorded in this cycle.</p>'
    return "".join(
        f'<details class="review-rule" open><summary>{_esc(c["front"])}</summary>{c["body"]}</details>'
        for c in cards
    )


def cycle_in_anki(course, cycle_no: int) -> bool:
    """True when the cycle's last lesson has its word cards in Anki, i.e. the cycle really exists in the deck. After a wipe it
    does not, whatever a saved review state still says."""
    last = archive.cycle_lessons(cycle_no)[-1]
    return bool(_invoke("findNotes", query=f'"deck:{course.deck_name}::Vocabulary" tag:lesson_{last:02d}'))


def current_cycle_no(course) -> int | None:
    """The most recently completed cycle for this course, or None if no cycle has been completed
    yet. Completed means the cycle's last lesson has its word cards in Anki: read from the cards,
    not from the archive, which also holds lessons whose cards were wiped and not replayed yet. Used outside
    the review page too (scripts/weekly_voice_prompt.py,
    scripts/process_voice_notes.py) so the weekly speaking-practice habit
    targets the same word set as the writing task above -- one cycle, one
    set of target words, reused everywhere."""
    for cycle_no in range(archive.completed_cycles(len(archive.ordered_lessons(course.id))), 0, -1):
        if cycle_in_anki(course, cycle_no):
            return cycle_no
    return None


def cycle_writing_words(course, cycle_no: int, limit: int = _WRITING_TASK_WORDS) -> list[str]:
    """Plain-text terms for a cycle's most-forgotten words (same ranking as
    the writing task above) -- the shared word list handed to both the
    writing-correction button and the weekly voice-note check."""
    notes = _cycle_lapse_ranked_words(f"{course.deck_name}::Vocabulary", f"cycle_{cycle_no:02d}")
    return [_plain_term(n["fields"]["Front"]["value"]) for n in notes[:limit]]


def _writing_task_section(course, cycle_no: int) -> str:
    words = _cycle_lapse_ranked_words(f"{course.deck_name}::Vocabulary", f"cycle_{cycle_no:02d}")
    chosen = words[:_WRITING_TASK_WORDS]
    if not chosen:
        return '<p class="review-empty">Not enough data yet to pick words for the writing task.</p>'
    chips = "".join(
        f'<details class="review-chip"><summary>{_esc(_no_audio(n["fields"]["Front"]["value"]))}</summary>{_no_audio(n["fields"]["Back"]["value"])}</details>'
        for n in chosen
    )
    terms = [_plain_term(n["fields"]["Front"]["value"]) for n in chosen]
    words_json = html_mod.escape(json.dumps(terms, ensure_ascii=False), quote=True)
    return (
        f'<p class="review-instructions">Write a short story or a few sentences of your own (not copied from the stories) '
        f'using as many of these words as you can — these are the words you forget most, according to Anki:</p>'
        f'<div class="review-word-list">{chips}</div>'
        f'<textarea class="review-writing-box" id="writing-box-{cycle_no:02d}" '
        f'placeholder="Write here... (this text is saved only in your browser and is not uploaded anywhere unless you press Check)" '
        f'data-storage-key="cycle_{cycle_no:02d}_writing"></textarea>'
        f'<div class="review-correct-row">'
        f'<button type="button" class="review-correct-btn" '
        f'data-box="writing-box-{cycle_no:02d}" data-course="{_esc(course.id)}" data-words="{words_json}">Check ✓</button>'
        f'<span class="review-correct-status"></span>'
        f'</div>'
        f'<div class="review-correct-result" style="display:none"></div>'
    )


_PAGE_CSS = """
body { background:#1c1c1e; margin:0; padding:24px 16px 64px; }
.review-page { max-width: 760px; margin: 0 auto; font-family: -apple-system, "Segoe UI", Tahoma, Arial, sans-serif; color:#eee; }
.review-header { text-align:center; margin-bottom: 28px; }
.review-header h1 { font-size: 1.5em; margin-bottom: 4px; }
.review-header p { color:#9aa0a6; margin:0; }
.review-section { margin-bottom: 36px; }
.review-section > h2 { font-size:1.2em; color:#7fc8f8; border-bottom:1px solid #3a3a3c; padding-bottom:8px; margin-bottom:14px; text-align:left; }
.review-empty { color:#9aa0a6; text-align:left; }
.review-instructions { text-align:left; line-height:1.8; margin-bottom: 14px; }
details.review-story, details.review-rule { background:#2f2f31; border-radius:10px; margin-bottom:14px; }
details.review-story > summary, details.review-rule > summary { padding:12px 16px; cursor:pointer; font-weight:600; text-align:left; direction:ltr; }
/* A rule card's own title is English (Arabic only for some): align each by its own first strong character instead of forcing RTL. */
details.review-rule > summary { text-align:start; direction:ltr; unicode-bidi:plaintext; }
details.review-story > .story-content, details.review-rule > .rule-section { padding: 0 16px 16px; }
.review-leftover-label { text-align:left; color:#9aa0a6; font-size:0.85em; margin: 0 16px 8px; }
.review-story > .review-leftover-label + .review-word-list,
.review-story > .review-word-list { margin: 0 16px 16px; }
/* Direction must be explicit here: an RTL context would pack these English chips against the right edge and run them right-to-left (so the first-ranked word ends up last). The chips are English: lay them out LTR, from the left, in rank order. */
.review-word-list { display:flex; flex-wrap:wrap; gap:8px; direction:ltr; justify-content:flex-start; }
details.review-chip { background:#2f2f31; border-radius:8px; }
details.review-chip > summary {
  padding:8px 14px; cursor:pointer; direction:ltr; font-weight:600; list-style:none;
}
details.review-chip > summary::-webkit-details-marker { display:none; }
details.review-chip[open] { flex-basis:100%; }
details.review-chip > .vocab-back { padding: 0 14px 12px; }
details.review-chip > summary { background: rgba(90,169,230,0.12); }
.gw { position:relative; cursor:default; border-bottom:1px dashed #7fc8f8; padding-bottom:1px; }
.gw-tip {
  display:none; position:absolute; bottom:135%; left:50%; transform:translateX(-50%);
  direction:__DIR__; unicode-bidi:isolate; font-size:0.85em; color:#ffd479; background:#000;
  border:1px solid #444; border-radius:6px; padding:6px 12px; white-space:nowrap; z-index:50;
}
.gw:hover, .gw.gw-active { border-bottom-style:solid; }
.gw:hover .gw-tip, .gw.gw-active .gw-tip { display:block; }
.gw-chip {
  display:inline-block; direction:ltr; background:#2f2f31; border-bottom-style:dashed;
  border-radius:8px; padding:6px 12px; font-weight:600;
}
.gw-chip .gw-tip { white-space:normal; width:max-content; max-width:min(280px, 86vw); text-align:right; line-height:1.9; bottom:120%; }
"""

_PAGE_CSS += """
.review-writing-box { width:100%; min-height:160px; box-sizing:border-box; background:#2f2f31; color:#eee;
  border:1px solid #4a4a4d; border-radius:10px; padding:14px; font-size:1em; line-height:1.7; direction:ltr; resize:vertical;
  margin-top: 12px; }
.review-correct-row { display:flex; align-items:center; gap:12px; margin-top:10px; }
.review-correct-btn { background:#5aa9e6; color:#0d1b26; border:none; border-radius:8px; padding:10px 18px;
  font-weight:700; font-size:0.95em; cursor:pointer; }
.review-correct-btn:disabled { opacity:0.6; cursor:default; }
.review-correct-status { color:#9aa0a6; font-size:0.9em; }
.review-correct-result { margin-top:14px; background:#233a2e; border:1px solid #33513f; border-radius:10px; padding:14px 16px; }
.review-correct-result h4 { margin:0 0 8px; text-align:left; color:#8fd6a8; font-size:1em; }
.review-correct-result .rc-text { direction:ltr; text-align:left; line-height:1.7; white-space:pre-wrap; margin-bottom:10px; }
.review-correct-result .rc-feedback { direction:__DIR__; text-align:__START__; line-height:1.8; margin-bottom:10px; }
.review-correct-result .rc-words { direction:ltr; text-align:left; font-size:0.9em; color:#9aa0a6; }
.review-correct-result .rc-missing { color:#e6a15a; }
.review-correct-result.rc-error { background:#3a2323; border-color:#513333; }
.review-correct-result.rc-error .rc-text { color:#e68f8f; direction:ltr; text-align:left; }
"""
_PAGE_CSS = _PAGE_CSS.replace("__DIR__", DIR).replace("__START__", START)

_PAGE_SCRIPT = f"""
// Reset then measure+nudge a tip so it never clips against the browser
// window's own left/right edges (the story/rule cards no longer clip it
// against their own box -- see the module docstring -- so only the
// window edges are left to worry about).
function positionTip(el) {{
  var tip = el.querySelector('.gw-tip');
  if (!tip) return;
  tip.style.transform = 'translateX(-50%)';
  var margin = 8;
  var rect = tip.getBoundingClientRect();
  if (rect.left < margin) {{
    tip.style.transform = 'translateX(calc(-50% + ' + (margin - rect.left) + 'px))';
  }} else if (rect.right > window.innerWidth - margin) {{
    tip.style.transform = 'translateX(calc(-50% - ' + (rect.right - (window.innerWidth - margin)) + 'px))';
  }}
}}
document.querySelectorAll('.gw').forEach(function (el) {{
  // Hover shows the tip via pure CSS (:hover in _PAGE_CSS) -- positionTip
  // just nudges it after the browser has already made it visible/laid out.
  el.addEventListener('mouseenter', function () {{ positionTip(el); }});
  // Click is a tap fallback for touch screens, which have no hover state.
  el.addEventListener('click', function (ev) {{
    ev.stopPropagation();
    el.classList.toggle('gw-active');
    if (el.classList.contains('gw-active')) positionTip(el);
  }});
}});
document.addEventListener('click', function () {{
  document.querySelectorAll('.gw.gw-active').forEach(function (el) {{ el.classList.remove('gw-active'); }});
}});

document.querySelectorAll('textarea[data-storage-key]').forEach(function (box) {{
  var key = 'flashcard_review_' + box.dataset.storageKey;
  try {{
    var saved = localStorage.getItem(key);
    if (saved) box.value = saved;
  }} catch (e) {{}}
  box.addEventListener('input', function () {{
    try {{ localStorage.setItem(key, box.value); }} catch (e) {{}}
  }});
  // The correction shown under the box is restored too (saveResult, called after each successful
  // correction). Layout in both tasks: textarea -> .review-correct-row -> .review-correct-result.
  try {{
    var savedResult = JSON.parse(localStorage.getItem(key + '_result') || 'null');
    var resEl = box.nextElementSibling && box.nextElementSibling.nextElementSibling;
    if (savedResult && resEl && resEl.classList.contains('review-correct-result')) {{
      resEl.className = savedResult.cls;
      resEl.innerHTML = savedResult.html;
      resEl.style.display = 'block';
    }}
  }} catch (e) {{}}
}});

function saveResult(box, resultEl) {{
  try {{
    localStorage.setItem('flashcard_review_' + box.dataset.storageKey + '_result',
      JSON.stringify({{ cls: resultEl.className, html: resultEl.innerHTML }}));
  }} catch (e) {{}}
}}

document.querySelectorAll('.review-correct-btn').forEach(function (btn) {{
  btn.addEventListener('click', function () {{
    var box = document.getElementById(btn.dataset.box);
    var resultEl = btn.parentElement.nextElementSibling;
    var statusEl = btn.parentElement.querySelector('.review-correct-status');
    var text = (box.value || '').trim();
    if (!text) {{ statusEl.textContent = 'Write something first.'; return; }}
    var words = JSON.parse(btn.dataset.words);
    btn.disabled = true;
    statusEl.textContent = 'Checking ...';
    resultEl.style.display = 'none';
    fetch('http://127.0.0.1:{_LISTENER_PORT}/correct', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json', 'X-Review-Token': window.REVIEW_TOKEN }},
      body: JSON.stringify({{ text: text, words: words, course_id: btn.dataset.course }})
    }})
      .then(function (r) {{ return r.json().then(function (d) {{ return {{ ok: r.ok, data: d }}; }}); }})
      .then(function (res) {{
        statusEl.textContent = '';
        btn.disabled = false;
        resultEl.style.display = 'block';
        if (!res.ok) {{
          resultEl.className = 'review-correct-result rc-error';
          resultEl.innerHTML = '<div class="rc-text">Could not check: ' + (res.data.error || 'unknown error') +
            '<br>(make sure the listener is running in the background)</div>';
          return;
        }}
        var d = res.data;
        var missing = (d.missing_words || []).map(function (w) {{ return '<span class="rc-missing">' + w + '</span>'; }}).join(', ');
        resultEl.className = 'review-correct-result';
        resultEl.innerHTML =
          '<h4>Corrected text</h4><div class="rc-text">' + d.corrected_text + '</div>' +
          (d.feedback ? '<div class="rc-feedback">' + d.feedback + '</div>' : '') +
          '<div class="rc-words">Used: ' + (d.used_words || []).join(', ') +
          (missing ? ' — missed: ' + missing : ' — you used every word! 🎉') + '</div>';
        saveResult(box, resultEl);
      }})
      .catch(function (err) {{
        statusEl.textContent = '';
        btn.disabled = false;
        resultEl.style.display = 'block';
        resultEl.className = 'review-correct-result rc-error';
        resultEl.innerHTML = '<div class="rc-text">Could not reach the local listener. It usually comes back by itself within a few minutes (a guard restarts it); wait a moment and try again.</div>';
      }});
  }});
}});
"""


def generate_cycle_review(course, cycle_no: int, log=print) -> Path:
    """Builds (or rebuilds) cycle N's review sheet and returns its path.
    Safe to call again for a cycle that already has one -- e.g. after
    replaying/re-tagging lessons -- it just overwrites the file."""
    cycle_span = archive.cycle_lessons(cycle_no)
    lesson_range = f"{cycle_span[0]}-{cycle_span[-1]}"
    cards = _cycle_rule_cards(course, cycle_no)
    html_doc = f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<title>Cycle {cycle_no} review</title>
<style>{_NOTE_TYPE_CSS}
{_PAGE_CSS}{review_practice.PRACTICE_CSS}</style>
</head>
<body>
<div class="review-page">
  <div class="review-header">
    <h1>Cycle {cycle_no} review</h1>
    <p>Lessons {lesson_range}</p>
  </div>
  <div class="review-section">
    <h2>1. Re-read the stories (hover over any dotted-underlined word to see its meaning)</h2>
    {_story_section(course, cycle_no)}
  </div>
  <div class="review-section">
    <h2>2. Review the rules</h2>
    {_rules_section(course, cycle_no, cards)}
  </div>
  <div class="review-section">
    <h2>3. Write sentences using the rule patterns</h2>
    {review_practice.pattern_practice_section(course, cycle_no, cards)}
  </div>
  <div class="review-section">
    <h2>4. Writing task (this cycle's words)</h2>
    {_writing_task_section(course, cycle_no)}
  </div>
  {review_practice.done_button_html(course.id, cycle_no)}
</div>
<script>var REVIEW_TOKEN = "{review_token.token(REVIEWS_DIR)}";</script>
<script>{_PAGE_SCRIPT}{review_practice.PRACTICE_SCRIPT}</script>
</body>
</html>"""
    path = _review_path(course.id, cycle_no)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html_doc, encoding="utf-8")
    log(f"  Cycle {cycle_no} review sheet written: {path}")
    return path


def render_voice_result_html(course_id: str, cycle_no: int, source_name: str, result) -> str:
    """Builds the same-styled standalone HTML page as the cycle review for
    one processed weekly voice note (see scripts/process_voice_notes.py).
    `result` is a production.VoiceCheckResult."""
    missing = "".join(f'<span class="rc-missing">{_esc(w)}</span>' for w in result.missing_words)
    missing_line = f" — missed: {missing}" if result.missing_words else " — you used every word! 🎉"
    used_line = ", ".join(_esc(w) for w in result.used_words) or "(none)"
    return f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
<meta charset="utf-8">
<title>Voice note -- cycle {cycle_no}</title>
<style>{_NOTE_TYPE_CSS}
{_PAGE_CSS}</style>
</head>
<body>
<div class="review-page">
  <div class="review-header">
    <h1>Weekly voice note</h1>
    <p>Cycle {cycle_no} — {_esc(source_name)}</p>
  </div>
  <div class="review-section">
    <h2>Transcript (as spoken)</h2>
    <div class="rc-text" style="direction:ltr; text-align:left;">{_esc(result.transcript)}</div>
  </div>
  <div class="review-section">
    <h2>Corrected</h2>
    <div class="review-correct-result">
      <div class="rc-text">{_esc(result.corrected_text)}</div>
      <div class="rc-feedback">{_esc_mixed(result.feedback)}</div>
      <div class="rc-words">Used: {used_line}{missing_line}</div>
    </div>
  </div>
</div>
</body>
</html>"""


def maybe_generate_cycle_review(course, video_id: str, log=print, now: datetime | None = None) -> None:
    """Called after a lesson's cards are successfully pushed. If that lesson completed a cycle,
    builds the review sheet right away (so it is ready) and records the cycle as completed
    (review_state). It does NOT notify yet: the day after the cycle's last lesson belongs to review, so the reminder fires on
    the morning of the next day (scripts/cycle_review_reminder.py) and repeats until the learner
    presses "I finished the review".

    Non-fatal on purpose (same reasoning as push_story_card/plan_rule_updates in pipeline.py): a
    review-sheet hiccup must never be reported as that lesson's own failure."""
    try:
        cycle_no = cycle_completed_by(course, video_id)
        if cycle_no is None:
            return
        generate_cycle_review(course, cycle_no, log=log)
        review_state.mark_generated(REVIEWS_DIR, course.id, cycle_no, now or datetime.now())
        log(f"  Cycle {cycle_no} complete -- review sheet ready; reminder due the morning of day {archive.CYCLE_SIZE + 1} "
            "(scripts/cycle_review_reminder.py).")
    except Exception as e:
        log(f"    ⚠ Could not generate cycle review: {e}")
