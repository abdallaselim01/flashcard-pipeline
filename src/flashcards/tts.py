"""
Generates pronunciation audio for each new flashcard term and embeds it
directly into the card, instead of relying on Anki's {{tts}} template tag
(which needs a matching voice installed on whatever device reviews the
card -- brittle, and hit a hard OS-level wall on some Android devices
where the voice-pack install is non-responsive, with no
workaround).

Uses edge-tts (Microsoft Edge's neural TTS, free, no API key) instead of
gTTS: noticeably more natural-sounding, and lets you pick a specific
voice (including gender) per course instead of a single fixed voice per
language. See scripts/voice_picker.py to browse/audition voices yourself.

Baking the audio into the card at creation time means playback has zero
on-device dependency -- works on any Anki client, any OS, any language,
forever, once the card exists.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
from pathlib import Path

import edge_tts

from .config import TMP_DIR


def _sanitize_filename(text: str) -> str:
    """Truncating a long text's slug to a fixed length is exactly what
    creates the risk this function used to have no protection against:
    two DIFFERENT texts that happen to share the same first ~60
    characters (common for this course's story example sentences, which
    often get extended/rephrased for different vocabulary items pulled
    from the same passage -- e.g. a short "...a cozy rug in the living
    room..." example and a longer "...a cozy rug in the living room, a
    working shower..." example) produce an IDENTICAL filename once
    truncated. Found in production: this silently overwrote one card's
    audio with a different card's, entirely undetected until a user
    noticed the played audio didn't match the displayed example text.
    Appending a short hash of the FULL (untruncated) text whenever
    truncation actually happens makes the filename unique by content
    regardless of the shared prefix, while leaving short texts (the
    common case: single terms) with the same clean filenames as before."""
    slug = re.sub(r"[^A-Za-z0-9\u00e4\u00f6\u00fc\u00c4\u00d6\u00dc\u00df]+", "_", text).strip("_")
    # Always lowercase: Anki stores a new media file under a lowercase name, but when an identical file already exists
    # it returns the requested name unchanged. A sentence used by two cards therefore got one lowercase and one
    # capitalised reference, and the capitalised one points at a file that does not exist (it only "works" on a
    # case-insensitive Windows disk and fails on the phone).
    slug = slug.lower()
    if len(slug) > 60:
        content_hash = hashlib.md5(text.encode("utf-8")).hexdigest()[:8]
        slug = f"{slug[:51]}_{content_hash}"
    return slug or "audio"


# A single isolated letter (a phonetics card whose term is just "A") is mispronounced by edge-tts, and a spelled-out
# letter NAME is unreliable too (SSML phoneme tags cannot be passed through the library, which escapes its input).
# So for such a card anki.py passes the lesson's own EXAMPLE WORD as `speak_text`; the table below is only the
# fallback for when no example was given.
_GERMAN_LETTER_NAMES = {
    "a": "Ah", "\u00e4": "\u00c4h", "b": "Beh", "c": "Tseh", "d": "Deh",
    "e": "Eh", "f": "Eff", "g": "Geh", "h": "Hah", "i": "Ih", "j": "Jot",
    "k": "Kah", "l": "Ell", "m": "Emm", "n": "Enn", "o": "Oh",
    "\u00f6": "\u00d6h", "p": "Peh", "q": "Kuh", "r": "Err", "s": "Ess",
    "t": "Teh", "u": "Uh", "\u00fc": "\u00dch", "v": "Fau", "w": "Weh",
    "x": "Iks", "y": "Ypsilon", "z": "Tsett",
}

_ENGLISH_LETTER_NAMES = {
    "a": "Ay", "b": "Bee", "c": "See", "d": "Dee", "e": "Ee", "f": "Eff",
    "g": "Jee", "h": "Aitch", "i": "Eye", "j": "Jay", "k": "Kay", "l": "El",
    "m": "Em", "n": "En", "o": "Oh", "p": "Pee", "q": "Cue", "r": "Ar",
    "s": "Ess", "t": "Tee", "u": "You", "v": "Vee", "w": "Double-you",
    "x": "Ex", "y": "Why", "z": "Zee",
}

_LETTER_NAMES_BY_LOCALE = {"de": _GERMAN_LETTER_NAMES, "en": _ENGLISH_LETTER_NAMES}  # add a table here for another voice language


def _speakable_text(term: str, voice: str) -> str:
    """Fallback used only when no example word is available: the term
    itself, unless it's a single letter, in which case its constructed
    spoken name is substituted. Known to be unreliable for at least
    B/C/D/F (see module docstring) -- prefer passing `speak_text` to
    generate_audio() whenever an example word exists."""
    stripped = term.strip()
    if len(stripped) == 1 and stripped.isalpha():
        lang_prefix = voice.split("-")[0].lower()  # "en-US-BrianNeural" -> "en"
        names = _LETTER_NAMES_BY_LOCALE.get(lang_prefix)
        if names:
            name = names.get(stripped.lower())
            if name:
                return name
    return term


async def _synthesize(text: str, voice: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(str(out_path))


# A transient edge-tts hiccup (a websocket blip, a momentary Microsoft-side
# error) previously failed the WHOLE card silently on the first try -- no
# retry, just "card added without audio". Short, cheap backoff here (unlike
# the multi-minute waits used for YouTube's 429 in transcript.py, which is
# an actual rate limit that needs real time to clear): most edge-tts
# failures observed in practice clear on the very next attempt.
_TTS_RETRY_DELAYS_SECONDS = (2, 5)
# One synthesis (a word takes ~2s, a 1000-character story ~20s) that has not answered after this long is a stalled
# connection, not slow work: cut it and retry, instead of letting one silent socket freeze the whole lesson.
_TTS_TIMEOUT_SECONDS = 90

# When the service REFUSES us (HTTP 403/429 on the websocket handshake -- Microsoft's Edge TTS refused a
# burst of ~40 requests during one lesson's push and kept refusing for a while), retrying card after card
# only extends the block and stalls the lesson. After a refusal, synthesis is skipped for a while: the
# card is added without audio at once, and scripts/fill_missing_audio.py (run by the weekly deck
# health check's self-repair) puts the audio in when the service is back. A plain network blip is NOT a refusal and
# keeps the retries above.
_REFUSED_COOLDOWN_SECONDS = 600
_refused_until = 0.0
_REFUSAL_STATUSES = (403, 429)


def _is_refusal(error: Exception) -> bool:
    return getattr(error, "status", None) in _REFUSAL_STATUSES


def generate_audio(
    term: str, voice: str, course_id: str, log=print, speak_text: str | None = None
) -> Path | None:
    """Returns a temp mp3 path for pronunciation audio, or None if `voice`
    is empty (course has no TTS configured) or generation fails (network
    hiccup, etc -- non-fatal, the card still gets added without audio
    rather than blocking the whole run).

    `term` is always used for the output filename (keeps filenames stable/
    dedupable regardless of what's actually spoken). `speak_text`, if
    given, is what actually gets synthesized -- pass the lesson's own
    example word here for single-letter phonetics cards (see module
    docstring for why). Falls back to `_speakable_text(term, voice)` if
    `speak_text` isn't provided.
    """
    global _refused_until
    if not voice:
        return None
    if time.time() < _refused_until:
        log(f"    \u23ed TTS skipped for '{term}': the service refused requests a moment ago "
            "(scripts/fill_missing_audio.py adds the audio later).")
        return None

    tmp_dir = TMP_DIR / "tts"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{course_id}_{_sanitize_filename(term)}.mp3"
    out_path = tmp_dir / filename
    text_to_speak = speak_text if speak_text else _speakable_text(term, voice)

    last_error: Exception | None = None
    for attempt, delay in enumerate((0,) + _TTS_RETRY_DELAYS_SECONDS):
        if delay:
            log(f"    \u23f3 TTS hiccup for '{term}', retrying in {delay}s (attempt {attempt}/{len(_TTS_RETRY_DELAYS_SECONDS)}) ...")
            time.sleep(delay)
        try:
            asyncio.run(asyncio.wait_for(_synthesize(text_to_speak, voice, out_path), _TTS_TIMEOUT_SECONDS))
            return out_path
        except Exception as e:
            last_error = e
            if _is_refusal(e):
                _refused_until = time.time() + _REFUSED_COOLDOWN_SECONDS
                log(f"    \u26a0 TTS service refused the request for '{term}' ({e.status}): pausing TTS for "
                    f"{_REFUSED_COOLDOWN_SECONDS // 60} minutes; cards are added without audio meanwhile.")
                return None
            continue

    log(f"    \u26a0 TTS generation failed for '{term}' after {len(_TTS_RETRY_DELAYS_SECONDS)} retries: {last_error!r}")
    return None
