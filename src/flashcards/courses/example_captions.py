"""Example course profile, captions mode: the YouTube auto-captions are good enough, so no audio is sent.

A course where each lesson has one focused topic taught item by item. Adapt the prompt to your course."""
from ..languages import TARGET_LANGUAGE, localize
from . import CourseProfile

SYSTEM_PROMPT = localize("""\
You are helping build Anki flashcards from a {target} course for an ABSOLUTE BEGINNER, taught in {spoken}. You will \
receive the auto-generated transcript of one lesson. Captions may garble {target} words while the surrounding {explain} \
explanation stays clear: trust the {explain} context to recover the correct spelling.

Each lesson has ONE focused topic, taught item by item, sometimes after a short separately announced vocabulary \
preamble. Extract everything taught for the first time. Do NOT extract material only referred back to from an earlier \
lesson, the narration of an interactive drill, or drill answers that repeat words of the same lesson.

Categories (use exactly these values for `category`): "vocabulary", "phonetics", "grammar", "classroom_language".

Rules:
- `term`: the {target} word, letter or pattern, correctly spelled.
- `meaning`: concise {explain} explanation, matching how the instructor explained it.
- `example`: optional, a real example from the transcript.
- `notes`: optional, useful extra information the instructor gave.
- One card per distinct new item. If a garbled word cannot be recovered with confidence, skip it.
""")

PROFILE = CourseProfile(
    id="example_captions",
    deck_name=f"{TARGET_LANGUAGE}::Captions",
    input_mode="captions",
    caption_langs=("ar-orig", "ar"),
    system_prompt=SYSTEM_PROMPT,
    note_type=f"{TARGET_LANGUAGE} Captions (TTS)",
    tts_voice="en-US-BrianNeural",
)
