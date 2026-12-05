"""
Lesson transcript produced from the lesson AUDIO (Gemini), replacing YouTube's auto-captions
as the text the whole pipeline works from (CourseProfile.input_mode == "audio_transcript").

Why the captions had to go: YouTube treats this {spoken} English course as Arabic speech,
so its captions write the English sentences as garbled Arabic-script phonetics or broken Latin
("hous hiden", "overon groken") and drop Arabic vowels. Every later stage (term recovery,
meaning grounding, teacher-example grounding, the rule cards) then had to guess or gave up. The
audio itself carries the real words: transcribed from it, the English is spelled correctly and
the teacher's own explanations can be matched against it.

The risk of the replacement is the mirror image: a model asked to "transcribe" can ADD things (a
first experiment produced English renderings of Arabic sentences the teacher never said in
English). Text that enters the pipeline is the single source of truth for what the teacher said,
so nothing is accepted on trust:

  * the prompt demands a strictly verbatim, timestamped transcript;
  * check_transcript() is a deterministic quality gate on the result (timestamps, coverage of the
    whole lesson, no long gaps, plausible speech density) -- a truncated, padded or sparse
    transcript is rejected, not used;
  * a transcript that fails the gate is retried on the next model of the strong chain
    (models.py); if every model fails the lesson FAILS visibly (pipeline retry/toast). There is
    deliberately no silent fallback to a weaker source.

The timestamped original is archived next to the clean text (archive.transcript_timed), so any
doubtful line can be checked against the audio at that second.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from google import genai
from google.genai import types

from .languages import localize
from .extractor import _call_with_retry, _is_transient_error, _upload_and_wait
from .gateway import max_settings, settings_signature
from .models import REQUEST_TIMEOUT_MS, active_key, get_chain

TRANSCRIBE_PROMPT = localize("""\
You are a meticulous, literal transcriber. Transcribe the attached audio EXACTLY as spoken, in \
the order it is spoken, from the first word to the last.

The speaker is a teacher who teaches {target} in {spoken} and switches between \
the two languages constantly.

STRICT RULES
1. VERBATIM ONLY. Write only words that are actually spoken. NEVER translate, summarize, \
paraphrase, explain, correct the speaker, or add anything he did not say. If he says a sentence \
in {explain}, write ONLY that {explain} sentence -- do NOT add an {target} version of it. If he says a \
sentence in {target}, write ONLY that {target} sentence -- do NOT add an {explain} version of it. \
(His own translations, when he says them aloud, are transcribed like everything else.)
[[2. SCRIPT. Arabic speech is written in Arabic script, keeping his colloquial wording \
exactly as spoken (do not convert it to formal Arabic). {target} speech is written in Latin \
script with correct standard {target} spelling and punctuation. A single {target} word or \
expression spoken inside an Arabic sentence stays in Latin script inside that sentence \
(e.g. "كلمة shovel يعني جاروف").
3. SPELLING. Spell Arabic words in their standard spelling (hamzas, taa marbuta, long vowels). Colloquial speech pronounces some letters differently from how they are written: for example ق is pronounced as a glottal stop, so قلب sounds like ألب and قهوة sounds like أهوة. Write the word with the letter it is spelled with (قلب, not ألب); the word itself is what you heard, and only its spelling is judged from the context. This concerns only the letters of each word: the word stays as he says it, in its established colloquial spelling (دلوقتي, ده, تلاتة, كتير).
||2. SCRIPT. {explain} speech is written in its usual script, keeping his colloquial wording exactly as spoken (do not \
make it more formal). {target} speech is written in Latin script with correct standard {target} spelling and punctuation. A \
single {target} word or expression spoken inside an {explain} sentence stays as {target} inside that sentence.
3. SPELLING. Spell {explain} words in their standard spelling. The word stays as he says it; only its spelling is judged \
from the context.
]]4. LINES. One short spoken unit per line (a sentence, or one word/phrase he isolates together with \
the meaning he gives right after it). Start every line with its start time as [MM:SS] (use \
[H:MM:SS] after the first hour). Times must increase through the file.
5. UNCLEAR. If a passage is genuinely unintelligible write [unclear] for it. Never guess a \
word you cannot hear. Do not describe music, silence or sounds.
6. OUTPUT. Only the transcript lines. No title, no commentary, no markdown, no code fences.
""")

# ---- quality gate thresholds -------------------------------------------------------------
_MIN_LINES_PER_SECOND = 1 / 30       # at least one line per 30 s of lesson on average
_MIN_COVERAGE = 0.80                 # last timestamp must reach this share of the lesson length ...
_MAX_OVERRUN_SECONDS = 15            # ... and must not lie beyond its end (invented tail)
_MAX_GAP_SECONDS = 120               # no stretch of this length without a single line
_MAX_UNTIMED_SHARE = 0.05            # lines the model forgot to timestamp
_MAX_REGRESSIONS = 0.02              # share of lines whose time goes backwards by > 3 s
_WORDS_PER_SECOND = (0.4, 4.5)       # plausible speech density (below: omissions, above: padding)

# ---- circuit breaker --------------------------------------------------------------------
# When a model is overloaded (503 / timeouts) every attempt on it costs minutes before the chain
# moves on, and the next lesson would pay that again. A model that just failed that way is skipped
# for this long by later transcriptions in the same process (it is still tried last if every model
# of the chain is cooling down, so the chain never gives up merely because of the cooldown).
_COOLDOWN_SECONDS = 600
_cooldown_until: dict[str, float] = {}
# An "empty response" (no text, MALFORMED_RESPONSE ...) is not an outage by itself -- one lesson can trip
# a healthy model -- but a model that returns nothing on consecutive lessons is as good as down for this
# job, and each such attempt costs 50-85 seconds. A streak of them opens the same cooldown; any answer resets it.
_EMPTY_STREAK_LIMIT = 2
_empty_streak: dict[str, int] = {}
_REQUEST_TIMEOUT_MS = REQUEST_TIMEOUT_MS  # a healthy transcription of a 20-minute lesson takes ~1-3 minutes
_REQUEST_RETRIES = 1           # the next model of the chain is the real fallback

_LINE = re.compile(r"^\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]\s*(.*\S)\s*$")
_FENCE = re.compile(r"^```[a-zA-Z]*\s*$")


@dataclass(frozen=True)
class TimedLine:
    seconds: int
    text: str


@dataclass
class TranscriptionResult:
    text: str          # clean transcript: one line per spoken unit, no timestamps
    timed: str         # the same lines with their [MM:SS] prefixes, as produced
    model: str
    lines: list[TimedLine]


class TranscriptionError(RuntimeError):
    pass


def transcript_fingerprint() -> str:
    """Identifies the transcription prompt AND the API settings it runs with (gateway.settings_signature). A saved transcript is reused
    only while this still matches the one stored with it; change TRANSCRIBE_PROMPT or the settings and every saved transcript becomes
    stale, so the next time that lesson runs it is transcribed again from its archived audio (no download)."""
    import hashlib
    return hashlib.sha256((TRANSCRIBE_PROMPT + "\n" + settings_signature()).encode("utf-8")).hexdigest()[:16]


def _clock(seconds: int) -> str:
    h, rem = divmod(int(seconds), 3600)
    m, s = divmod(rem, 60)
    return f"[{h}:{m:02d}:{s:02d}]" if h else f"[{m:02d}:{s:02d}]"


def parse_timed(raw: str) -> tuple[list[TimedLine], int]:
    """(lines, number of untimed lines). A line without a timestamp is joined to the previous
    timed line (the model sometimes wraps one utterance) and counted, so the gate can reject a
    transcript where this happens a lot."""
    lines: list[TimedLine] = []
    untimed = 0
    for row in raw.splitlines():
        row = row.strip()
        if not row or _FENCE.match(row):
            continue
        m = _LINE.match(row)
        if m:
            a, b, c, text = m.groups()
            seconds = int(a) * 3600 + int(b) * 60 + int(c) if c is not None else int(a) * 60 + int(b)
            lines.append(TimedLine(seconds, text))
        else:
            untimed += 1
            if lines:
                lines[-1] = TimedLine(lines[-1].seconds, f"{lines[-1].text} {row}")
            else:
                lines.append(TimedLine(0, row))
    return lines, untimed


def check_transcript(lines: list[TimedLine], untimed: int, duration: float | None) -> list[str]:
    """Problems that make a transcript unusable (empty list = accepted). Deterministic, so a
    truncated, padded, sparse or mis-timed transcript can never pass on a model's say-so."""
    problems: list[str] = []
    if not lines:
        return ["empty transcript"]
    if untimed / (len(lines) + untimed) > _MAX_UNTIMED_SHARE:
        problems.append(f"{untimed} line(s) without a timestamp")
    backwards = sum(1 for a, b in zip(lines, lines[1:]) if b.seconds < a.seconds - 3)
    if backwards / len(lines) > _MAX_REGRESSIONS:
        problems.append(f"timestamps go backwards {backwards} time(s)")
    last = lines[-1].seconds
    words = sum(len(l.text.split()) for l in lines)
    if duration:
        if len(lines) < max(10, duration * _MIN_LINES_PER_SECOND):
            problems.append(f"only {len(lines)} lines for a {duration / 60:.0f}-minute lesson")
        if last < duration * _MIN_COVERAGE:
            problems.append(f"stops at {_clock(last)} of {_clock(int(duration))} (truncated?)")
        if last > duration + _MAX_OVERRUN_SECONDS:
            problems.append(f"has lines at {_clock(last)}, past the end of the lesson ({_clock(int(duration))})")
        lo, hi = _WORDS_PER_SECOND
        density = words / duration
        if not lo <= density <= hi:
            problems.append(f"{density:.2f} words/second is not plausible speech ({lo}-{hi})")
    gaps = [(a.seconds, b.seconds) for a, b in zip(lines, lines[1:]) if b.seconds - a.seconds > _MAX_GAP_SECONDS]
    if gaps:
        problems.append(f"{len(gaps)} gap(s) over {_MAX_GAP_SECONDS}s without text, first at {_clock(gaps[0][0])}")
    return problems


def _finish_reason(response) -> str:
    try:
        reason = response.candidates[0].finish_reason
        return getattr(reason, "name", str(reason))
    except Exception:  # noqa: BLE001 - diagnostics only
        return "unknown"


def _generate(client, model: str, audio_file, lesson_title: str, log) -> str:
    # Deliberately NO `temperature` and NO `max_output_tokens`. Verified by probing the real lesson:
    # with max_output_tokens=65536 the strong models spend their thinking budget and return nothing
    # (finish_reason=MALFORMED_RESPONSE, empty text), and pinning temperature to 0 risks repetition
    # loops on a long transcription. The same request without them returns the full transcript.
    # Determinism is not needed: check_transcript() decides whether a result is acceptable.
    response = _call_with_retry(
        lambda: client.models.generate_content(
            model=model,
            contents=[audio_file, f"Transcribe this lesson's audio now. (Lesson title, for context only: {lesson_title})"],
            config=types.GenerateContentConfig(
                system_instruction=TRANSCRIBE_PROMPT,
                http_options=types.HttpOptions(timeout=_REQUEST_TIMEOUT_MS),
                **max_settings(),
            ),
        ),
        log=log,
        max_retries=_REQUEST_RETRIES,
    )
    text = response.text or ""
    if not text.strip():
        raise RuntimeError(f"empty response (finish_reason={_finish_reason(response)})")
    return text


def _order_by_availability(chain: list[str], log) -> list[str]:
    """The chain with models that recently failed as unavailable moved to the end (soonest-to-recover
    first), so a known-down model does not cost minutes on every lesson."""
    now = time.time()
    cooling = [m for m in chain if _cooldown_until.get(m, 0) > now]
    if not cooling:
        return list(chain)
    for m in cooling:
        log(f"  skipping {m} for now: it was unavailable {int(_COOLDOWN_SECONDS - (_cooldown_until[m] - now))}s ago")
    return [m for m in chain if m not in cooling] + sorted(cooling, key=lambda m: _cooldown_until[m])


def transcribe_audio(
    audio_path: str,
    duration: float | None = None,
    lesson_title: str = "",
    models: list[str] | None = None,
    log=print,
) -> TranscriptionResult:
    """Transcribe a lesson's audio file; raises TranscriptionError when no model of the strong
    chain produces a transcript that passes check_transcript()."""
    api_key = active_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")
    client = genai.Client(api_key=api_key)
    chain = _order_by_availability(models or get_chain(), log)

    log("  uploading audio to Gemini ...")
    audio_file = _upload_and_wait(client, audio_path, log=log)
    failures: list[str] = []
    try:
        for model in chain:
            log(f"  transcribing with {model} ...")
            t0 = time.time()
            try:
                raw = _generate(client, model, audio_file, lesson_title, log)
            except Exception as e:  # noqa: BLE001 - any failure falls through to the next model
                if _is_transient_error(e):
                    _cooldown_until[model] = time.time() + _COOLDOWN_SECONDS
                elif str(e).startswith("empty response"):
                    _empty_streak[model] = _empty_streak.get(model, 0) + 1
                    if _empty_streak[model] >= _EMPTY_STREAK_LIMIT:
                        _cooldown_until[model] = time.time() + _COOLDOWN_SECONDS
                        _empty_streak[model] = 0
                failures.append(f"{model}: {e}")
                log(f"    \u2717 {model} failed after {time.time() - t0:.1f}s: {e}")
                continue
            _empty_streak.pop(model, None)  # it answered: whatever the gate says, it is not returning nothing
            lines, untimed = parse_timed(raw)
            problems = check_transcript(lines, untimed, duration)
            from . import audit
            audit.save(f"transcription_raw_{model}", raw)
            audit.event("transcription_checked", model=model, lines=len(lines), untimed=untimed, audio_seconds=duration,
                        problems=problems, seconds=round(time.time() - t0, 1))
            if problems:
                failures.append(f"{model}: rejected ({'; '.join(problems)})")
                log(f"    \u2717 {model} transcript rejected by the quality gate: {'; '.join(problems)}")
                continue
            log(f"    \u2713 {model}: {len(lines)} lines in {time.time() - t0:.1f}s, passed the quality gate")
            return TranscriptionResult(
                text="\n".join(l.text for l in lines),
                timed="\n".join(f"{_clock(l.seconds)} {l.text}" for l in lines),
                model=model,
                lines=lines,
            )
    finally:
        try:
            client.files.delete(name=audio_file.name)
        except Exception:  # noqa: BLE001 - best effort; uploaded files expire by themselves anyway
            pass
    raise TranscriptionError("no model produced an acceptable transcript: " + " | ".join(failures))
