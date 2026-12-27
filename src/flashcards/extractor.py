"""
Sends lesson content (text transcript OR raw audio, depending on the
course's input_mode) to Gemini and gets back structured flashcard items.

Model fallback: tries GEMINI_MODELS in order (strongest first). Falls
through to the next model on quota errors (429) or model-unavailable
errors, so a burned-out daily quota on the top model doesn't block you —
it just costs you some quality for that run.

Retry policy: a model gets ONE attempt per pass. Any failure (503, timeout, quota, ...) moves on at
once to the next model in the chain; when EVERY model has failed, the pipeline waits and restarts the
whole chain from the first model (pipeline._with_outer_retry, 3 / 6 / 12 minutes). A saturated model is
not hammered with back-off retries -- the next model is tried instead. (Daily-quota errors stop the
restarts: waiting would not help.) `_call_with_retry` can still retry the same model when a caller asks
for it with max_retries > 0 (audio_transcript does, with its own tuning).
"""
from __future__ import annotations
from . import settings

import time
import json
from dataclasses import dataclass, field

from google import genai
from google.genai import types
from pydantic import BaseModel

from .courses import CourseProfile
from .grounding import contains_phrase, ground_items, ground_teacher_examples, normalize, strip_gloss_echo_items
from .languages import EXPLANATION_LANGUAGE, IS_ARABIC
from .meaning_repair import repair_and_filter
from .gateway import call_chain, evict, make_client, max_settings  # noqa: F401  (call_chain is re-exported: the model-chain primitive is gateway.call_chain)
from .models import REQUEST_TIMEOUT_MS, active_key, get_chain, note_failure

# Substrings (checked case-insensitively) that mark an error as a *temporary*
# glitch worth retrying on the same model, rather than a permanent failure
# that should fall straight through to the next model in the fallback chain.
_TRANSIENT_ERROR_MARKERS = (
    "503",
    "unavailable",
    "overloaded",
    "internal error",
    "internal_error",
    "deadline exceeded",
    "deadline_exceeded",
    "timeout",
    "timed out",
    "connection reset",
    "connection aborted",
    "temporarily",
    "try again",
)


def _is_transient_error(e: Exception) -> bool:
    msg = str(e).lower()
    return any(marker in msg for marker in _TRANSIENT_ERROR_MARKERS)


def _call_with_retry(fn, log=print, max_retries: int = 0, base_delay: float = 2.0):
    """Calls fn(). By default (max_retries=0) that is a single attempt: a failure is raised at once and the
    caller's model chain moves to the next model. With max_retries > 0 it retries with exponential backoff (base_delay,
    base_delay*2, base_delay*4, ...) as long as the raised error looks
    transient (see _is_transient_error). Any non-transient error, or a
    transient one that's still failing after max_retries attempts, is
    re-raised so the caller's existing model-fallback logic handles it."""
    attempt = 0
    while True:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - re-raised below when not retryable
            note_failure(e)  # a 429 tells how long the model is closed: skip it until then (models.py)
            attempt += 1
            if not _is_transient_error(e) or attempt > max_retries:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            log(f"    transient error ({e}); retrying in {delay:.0f}s (attempt {attempt}/{max_retries}) ...")
            time.sleep(delay)


class ComparePart(BaseModel):
    """One side of a 'term vs. term' contrast item (category="differences").
    Structured the same way rule_merge.RuleSection is -- a schema field the
    model MUST populate correctly, not a text convention ("term = def | ...")
    embedded in `meaning` that a rendering-side regex has to re-parse and can
    silently fail to match. See anki.py's _format_back, which now renders
    directly from VocabItem.compare instead of guessing from free text."""
    term: str
    definition: str
    gloss: str = ""  # the plain Arabic equivalent of THIS word (e.g. "عشبة"); see GLOSS rules in the course prompt


class TeacherExample(BaseModel):
    """An example sentence the INSTRUCTOR gave for a term outside the story section.
    `source` is the transcript excerpt where he says it -- machine-checked against the
    transcript by grounding.ground_teacher_examples, so an invented sentence is dropped."""
    sentence: str
    source: str = ""


class VocabItem(BaseModel):
    term: str
    meaning: str
    meaning_source: str = ""  # exact excerpt copied from the transcript; see grounding.py
    example: str = ""
    notes: str = ""
    category: str  # allowed values are defined per-course in its system_prompt
    meaning_status: str = ""  # set by code (grounding.py), never by the model
    teacher_examples: list[TeacherExample] = []  # extra instructor-given examples (besides the story `example`)
    compare: list[ComparePart] = []  # only populated for category="differences" (2+ contrasted terms); see ComparePart
    body: str = ""  # differences cards: the whole comparison in the teacher's own order (points and \u00bb example paragraphs); see anki._render_body
    review_flags: list[str] = []  # set by the sectioned extraction: checks that tripped (the card is KEPT and tagged review-flag, never dropped)


class RuleItem(BaseModel):
    """One lesson's contribution to a grammar rule that may be taught
    gradually across many lessons (see CourseProfile.extract_rules and
    rule_merge.py). Not a flashcard by itself -- this is the raw per-lesson
    material that rule_merge.py later folds into that rule's single
    cumulative Anki card."""
    parent_rule: str  # e.g. "Simple Past Tense" -- a clear, natural name for the overarching rule
    sub_topic: str  # what THIS lesson specifically covers about it, e.g. "regular verb -ed endings"
    explanation: str  # the teacher's own explanation, kept close to how it was actually said
    examples: list[str] = []  # verbatim example sentences from the lesson illustrating this part


class ExtractionResult(BaseModel):
    items: list[VocabItem]
    story_text: str = ""  # only populated for courses with CourseProfile.extract_story=True
    rules: list[RuleItem] = []  # only populated for courses with CourseProfile.extract_rules=True


@dataclass
class ExtractionOutcome:
    items: list[VocabItem]
    model_used: str
    story_text: str = ""
    rules: list[RuleItem] = field(default_factory=list)
    skipped_unverified: list[str] = field(default_factory=list)  # set by the pipeline after verify_items: terms dropped (no checkable meaning)
    story_title: str = ""  # a short title taken from the story's content (single-call extraction); empty = fall back to the lesson title
    recall_done: bool = False  # set by completion.py when the recall review of this extraction already ran (it is not repeated after the push)


def _report_grounding(stats: dict, log) -> None:
    log(f"  Meaning grounding: {stats['verified']} verified, {stats['reworded']} reworded, "
        f"{stats['unverified']} unverified.")
    flagged = stats["unverified_terms"] + stats["reworded_terms"]
    if flagged:
        log(f"    \u26a0 meanings not yet the instructor's exact words (before gloss selection; the final tags are reported after it): {flagged}")


def _report_examples(stats: dict, log) -> None:
    log(f"  Teacher examples: {stats['kept']} kept, {stats['dropped']} dropped (not found in transcript / not about the term).")
    if stats["dropped_terms"]:
        log(f"    dropped examples for: {stats['dropped_terms']}")
    if stats["missing_gloss"]:
        log(f"    \u26a0 differences items without a per-word Arabic gloss: {stats['missing_gloss']}")


def _get_models(course: CourseProfile) -> list[str]:
    return get_chain(course.gemini_models)  # single source of truth: models.py


def _upload_and_wait(client: genai.Client, audio_path: str, log=print, timeout: int = 120):
    f = client.files.upload(file=audio_path)
    deadline = time.time() + timeout
    while f.state.name == "PROCESSING" and time.time() < deadline:
        time.sleep(2)
        f = client.files.get(name=f.name)
    if f.state.name != "ACTIVE":
        raise RuntimeError(f"Audio upload did not become ACTIVE (state={f.state.name})")
    return f


def verify_items(course, items: list, transcript_text: str | None, log=print, strict: bool = False) -> list[str]:
    """THE verification stage, run once on the FINAL items (after completeness and proofreading), so what is
    checked is exactly what will become a card: ground the meanings against the transcript (code), then SELECT
    each term's meaning from the teacher's own statements (meaning_repair: the model lists and classifies them,
    code ranks and verifies -- so the same lesson gives the same card every run), ground the teacher examples,
    strip gloss echoes. Works in place (unverifiable terms are removed from `items`) and returns the terms it
    removed. `strict`: raise when no model could be reached (the pipeline's outer retry then waits) instead of
    keeping the extraction's own glosses. Nothing is verified earlier on purpose: a later edit (proofreading)
    would bypass the check."""
    skipped: list[str] = []
    if transcript_text:
        if course.ground_meanings:
            _report_grounding(ground_items(items, transcript_text), log)
            skipped = repair_and_filter(course, items, transcript_text, log, select_all=True, strict=strict)
        _report_examples(ground_teacher_examples(items, transcript_text), log)
    strip_gloss_echo_items(items)
    return skipped


class ExtractionIncomplete(RuntimeError):
    """A well-formed answer that does not match the lesson's structure (a section the instructor announces is missing):
    treated like any bad output, so the next model / pass tries again."""


def structure_problem(course: CourseProfile, parsed, transcript_text: str | None) -> str:
    """'' when the extraction matches what the transcript announces; otherwise what is missing. The instructor names
    each section aloud in every lesson (course.announced_sections): a transcript that announces the story or the
    deep dive, with an answer that has no story / no rules, is an incomplete answer, never a lesson without them."""
    if not (course.announced_sections and transcript_text):
        return ""
    hay = normalize(transcript_text)
    produced = {
        "vocabulary": any(getattr(it, "category", "") == "vocabulary" for it in parsed.items),
        "story": bool((parsed.story_text or "").strip()),
        "rules": bool(parsed.rules),
    }
    missing = [kind for kind, spoken in course.announced_sections
               if contains_phrase(hay, normalize(spoken)) and not produced.get(kind, True)]
    return ("the transcript announces its " + ", ".join(missing) + " section(s) but the answer has none of them") if missing else ""


def extract_items(
    course: CourseProfile,
    lesson_title: str = "",
    transcript_text: str | None = None,
    audio_path: str | None = None,
    log=print,
) -> ExtractionOutcome:
    api_key = active_key()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set (check your .env)")

    if course.text_input and not transcript_text:
        raise ValueError(f"Course '{course.id}' needs transcript_text")
    if course.input_mode == "audio" and not audio_path:
        raise ValueError(f"Course '{course.id}' needs audio_path")

    client = make_client()
    models = _get_models(course)

    if course.input_mode == "audio":
        log("  uploading audio to Gemini ...")
        audio_file = _upload_and_wait(client, audio_path, log=log)
        contents = [audio_file, f"Lesson title: {lesson_title}"]
    else:
        contents = f"Lesson title: {lesson_title}\n\nTranscript:\n{transcript_text}"

    def attempt(model_name):
        config = types.GenerateContentConfig(
            system_instruction=course.system_prompt,
            response_mime_type="application/json",
            response_schema=ExtractionResult,
            temperature=0.2,
            **max_settings(),
            http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
        )
        response = client.models.generate_content(model=model_name, contents=contents, config=config)
        parsed = response.parsed
        if parsed is None:
            parsed = ExtractionResult.model_validate(json.loads(response.text))
        problem = structure_problem(course, parsed, transcript_text)
        if problem:
            evict(contents, config)  # the retry must be a real call, not this same answer from the cache
            raise ExtractionIncomplete(problem)
        return parsed

    model_name, parsed = call_chain(models, attempt, log, "extract")
    # Raw items: verification happens once, later, on the final text (verify_items).
    return ExtractionOutcome(items=parsed.items, model_used=model_name, story_text=parsed.story_text, rules=parsed.rules)


class MissingVocabResult(BaseModel):
    missing_items: list[VocabItem]


# the completeness pass repeats while it still finds words, at most this many times
COMPLETENESS_ROUNDS = settings.get("extraction.completeness_rounds")


def verify_vocab_completeness(
    course: CourseProfile,
    lesson_title: str,
    transcript_text: str,
    already_extracted_terms: list[str],
    log=print,
) -> list[VocabItem]:
    """Second-pass completeness check for the فقرة الكلمات (vocabulary)
    section, run AFTER the main extract_items() call.

    Why this exists: the main extraction call asks the model to do FOUR
    separate exhaustive-enumeration subtasks at once (reconstruct the story,
    extract every grammar rule, extract every differences pair, extract
    every vocabulary word) from one long transcript, constrained to a JSON
    schema the whole time. That combination -- several "list everything"
    tasks bundled into one schema-constrained call on a long, messy
    caption-garbled transcript -- is a real, known source of incomplete
    recall on enumeration tasks (confirmed in practice: multiple lessons
    were found, on manual review, to be missing vocabulary words that were
    clearly taught and clearly reconstructable). Asking the model to do ONE
    narrower thing this time -- "here's what was already found, is
    anything missing?" -- is a much lighter cognitive load than generating
    the full list from scratch, so it catches gaps the first pass missed
    without having to trust that pass to be exhaustive on its own.

    Deliberately reuses course.system_prompt as the system_instruction (so
    the same category/meaning/caption-garbling rules apply identically to
    the extra items this finds) rather than a separate, hand-maintained
    prompt that could drift out of sync with it.

    It covers BOTH item-producing sections: the vocabulary section and the words the instructor highlights in the
    story (a miss there used to have no safety net at all). The pipeline repeats it while it keeps finding words.

    Never raises: a failure here should not block the pipeline on an
    already-completed extraction. Returns an empty list (meaning "nothing
    extra found, or the check itself failed") rather than propagating the
    error -- the caller proceeds with what the main pass already found
    either way, exactly as it did before this check existed."""
    api_key = active_key()
    if not api_key:
        log("    \u26a0 Skipping vocab-completeness check: GEMINI_API_KEY not set.")
        return []

    client = make_client()
    models = _get_models(course)

    SECTION_WORDS = "فقرة الكلمات" if IS_ARABIC else "vocabulary"
    SECTION_STORY = "فقرة القصة" if IS_ARABIC else "story"
    terms_list = "\n".join(f"- {t}" for t in already_extracted_terms) or "(none extracted yet)"
    contents = f"""Lesson title: {lesson_title}

Transcript:
{transcript_text}

--- VERIFICATION TASK (second pass) ---
The following vocabulary terms have ALREADY been extracted from this \
lesson's {SECTION_WORDS} section, using the same rules described in the \
system instructions above:
{terms_list}

Your ONLY job now is to find any ADDITIONAL word or expression the \
instructor introduces and explains in {SECTION_WORDS}, OR isolates and explains in {SECTION_STORY} (after a story chunk he stops on a word or phrase and gives its {EXPLANATION_LANGUAGE} meaning), that is NOT already in \
the list above. Apply the exact same extraction rules from the system \
instructions (term correction, the English-then-Arabic `meaning` format, \
the `example` rule, caption-garbling rule, etc.) to any such item. Do NOT \
return anything already in the list above -- only genuinely missing items. \
A word he explains ONLY while explaining a longer phrase (the part of a phrase he glosses on its own, or the \
word a term comes from) belongs in that phrase's note, not in an item of its own; and a word the story merely \
uses, without him stopping on it, is not an item either. \
If you find nothing missing, return an empty list for `missing_items`."""

    def attempt(model_name):
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=course.system_prompt,
                response_mime_type="application/json",
                response_schema=MissingVocabResult,
                temperature=0.1,
                **max_settings(),
                http_options=types.HttpOptions(timeout=REQUEST_TIMEOUT_MS),
            ),
        )
        parsed = response.parsed
        if parsed is None:
            parsed = MissingVocabResult.model_validate(json.loads(response.text))
        return parsed

    # Raises when every model fails (the pipeline retries and, failing that, says the check did not run).
    # Raw items: verified together with the rest by verify_items().
    return call_chain(models, attempt, log, "completeness")[1].missing_items
