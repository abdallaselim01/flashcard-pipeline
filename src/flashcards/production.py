"""
Production tools (phase 3 of the teacher's study method): writing
correction and weekly speaking practice. Both go through the gateway
(gateway.call_chain: key choice, rate-limit waits, quota handling) like every
other AI stage, rather than building their own client.

- correct_writing(): used by the review page's "Check" button (via
  listener.py's /correct endpoint) -- checks which of the cycle's words the
  learner actually used and fixes grammar/spelling without changing their
  own phrasing.
- transcribe_and_check(): used by scripts/process_voice_notes.py -- sends a
  learner's own weekly voice recording straight to Gemini as audio (same
  technique as the audio-mode courses in courses/example_audio.py) and gets
  back a transcript + light correction + which target words were used.
"""
from __future__ import annotations

from .languages import EXPLANATION_LANGUAGE, localize
from .gateway import call_chain, make_client, max_settings
from .models import REQUEST_TIMEOUT_MS, active_key

from google.genai import types
from pydantic import BaseModel

from .courses import CourseProfile
from .extractor import _get_models, _upload_and_wait

_CORRECTION_SYSTEM_PROMPT = localize("""\
You are a supportive {target} writing coach for an {spoken}-speaking \
learner. You will receive a list of target {target} words/expressions and a \
short piece of {target} writing the learner wrote themselves, trying to use \
those words.

Your job:
1. `corrected_text`: the learner's text with ONLY grammar, spelling, and \
   word-choice errors fixed -- correct their {target}, don't rewrite their \
   ideas, sentence structure, or voice. If a sentence is already correct, \
   leave it untouched. If the text is empty or not a genuine attempt, \
   return it unchanged.
2. `used_words`: which of the target words/expressions the learner actually \
   used somewhere in their text (match loosely -- an inflected form like \
   "bought" counts as using "buy").
3. `missing_words`: the target words/expressions they did NOT use.
4. `feedback`: 1-3 short, encouraging sentences in <<{dialect} ||>>colloquial \
   {explain} ({register}) pointing out the MOST IMPORTANT pattern in \
   their mistakes (if any) -- not a line-by-line list, just the one or two \
   things most worth them noticing. If there were no real mistakes, say so \
   warmly instead of inventing something to fix. Keep {target} technical \
   terms (grammar terms, the words themselves) in {target} within the \
   {explain} text.
""")

_VOICE_SYSTEM_PROMPT = localize("""\
You are a supportive {target} speaking coach for an {spoken}-speaking \
learner. You will receive an audio recording: the learner speaking freely \
in {target} (no script), summarizing their impressions of a recent lesson \
cycle -- new words, anything that felt strange, general thoughts -- as part \
of a weekly speaking-practice habit. You will also receive a list of that \
cycle's target words/expressions.

Your job:
1. `transcript`: a clean, accurate transcript of exactly what they said in \
   {target}, fixing only genuinely mis-heard words, not their grammar.
2. `corrected_text`: the SAME content, but with grammar/word-choice errors \
   a learner would want corrected -- keep their own phrasing and ideas, \
   don't rewrite into a different style.
3. `used_words`: which target words/expressions they actually used.
4. `missing_words`: which they did not use.
5. `feedback`: 2-4 short, encouraging sentences in <<{dialect} ||>>colloquial \
   {explain} ({register}) on pronunciation/fluency/grammar patterns \
   worth their attention -- pick the most useful few things, not an \
   exhaustive list. Keep {target} technical terms in {target} within the \
   {explain} text.
If the recording is silent, empty, or not {target} speech, say so plainly in \
`feedback` and leave the other fields empty/unchanged.
""")


_PATTERN_SYSTEM_PROMPT = localize("""\
You are a supportive {target} writing coach for an {spoken}-speaking learner. You will \
receive ONE grammar pattern the learner has just studied -- the rule it belongs to, the specific \
pattern, the teacher's explanation (in {explain}) and model example sentences -- and the sentence(s) \
the learner wrote THEMSELVES to practise exactly that pattern.

Your job:
1. `corrected_text`: their text with ONLY grammar, spelling, and word-choice errors fixed. Keep \
   their ideas, vocabulary and sentence structure; leave correct sentences untouched. If the text \
   is empty or not a genuine attempt, return it unchanged.
2. `followed_pattern`: true only if every sentence they wrote to practise the pattern really uses \
   it and forms it correctly (right auxiliary, right verb form, right structure). false if any \
   attempted sentence uses a different structure, or the pattern itself is formed wrongly. Slips \
   unrelated to the pattern (articles, spelling, prepositions) do not count against it.
3. `feedback`: 1-3 short, encouraging sentences in <<{dialect} ||>>colloquial {explain}<< ({register})||>>: \
   say plainly whether the pattern was applied, and point at the single most useful correction. If \
   they nailed it, say so warmly instead of inventing something to fix. Keep {target} grammar terms \
   and the learner's own words in {target} inside the {explain} text.
""")


class PatternCheckResult(BaseModel):
    corrected_text: str
    followed_pattern: bool
    feedback: str = ""


class CorrectionResult(BaseModel):
    corrected_text: str
    used_words: list[str] = []
    missing_words: list[str] = []
    feedback: str = ""


class VoiceCheckResult(BaseModel):
    transcript: str
    corrected_text: str = ""
    used_words: list[str] = []
    missing_words: list[str] = []
    feedback: str = ""


def _run_schema_call(course: CourseProfile, system_prompt: str, contents, schema, log=print):
    """One structured Gemini call through the gateway (the same call_chain every other AI stage uses): the key is picked per call
    (the fallback key only while the primary's quota is closed), a short rate limit is waited out, an overloaded model is asked
    again, and a quota closed on every key raises gateway.QuotaExhausted with the time it reopens.
    `contents` is the prompt, or a function of the client that builds it inside the attempt -- a file uploaded for one key is not
    visible to the other, so an upload has to happen per attempt."""
    if not active_key():
        raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")
    client = make_client()

    def attempt(model_name):
        response = client.models.generate_content(
            model=model_name,
            contents=contents(client) if callable(contents) else contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=schema,
                **max_settings(),
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
            ),
        )
        if response.parsed is None:
            raise ValueError("unparsable response")
        return response.parsed

    return call_chain(_get_models(course), attempt, log, "production")[1]


def correct_writing(course: CourseProfile, words: list[str], text: str, log=print) -> CorrectionResult:
    words_list = "\n".join(f"- {w}" for w in words) or "(no target words given)"
    contents = f"Target words/expressions:\n{words_list}\n\nLearner's text:\n{text}"
    return _run_schema_call(course, _CORRECTION_SYSTEM_PROMPT, contents, CorrectionResult, log=log)


def transcribe_and_check(course: CourseProfile, audio_path: str, words: list[str], log=print) -> VoiceCheckResult:
    words_list = "\n".join(f"- {w}" for w in words) or "(no target words given)"

    def contents(client):
        log("  uploading voice note to Gemini ...")
        return [_upload_and_wait(client, audio_path, log=log), f"This cycle's target words/expressions:\n{words_list}"]

    return _run_schema_call(course, _VOICE_SYSTEM_PROMPT, contents, VoiceCheckResult, log=log)


def correct_pattern_writing(course: CourseProfile, pattern: dict, text: str, log=print) -> PatternCheckResult:
    """`pattern` = {"rule", "title", "explanation", "examples"} (one rule-card section, as the review
    page embeds it in the practice button)."""
    examples = "\n".join(f"- {e}" for e in (pattern.get("examples") or [])) or "(none)"
    contents = (
        f"GRAMMAR RULE: {pattern.get('rule', '')}\n"
        f"PATTERN: {pattern.get('title', '')}\n"
        f"TEACHER'S EXPLANATION ({EXPLANATION_LANGUAGE}):\n{pattern.get('explanation', '')}\n\n"
        f"MODEL EXAMPLES:\n{examples}\n\n"
        f"LEARNER'S TEXT:\n{text}"
    )
    return _run_schema_call(course, _PATTERN_SYSTEM_PROMPT, contents, PatternCheckResult, log=log)
