"""Example course profile, audio mode: the lesson audio goes straight to the model (use when there are no usable captions).

An absolute-beginner course where everything introduced for the first time becomes a card. Adapt the prompt to your course."""
from ..languages import TARGET_LANGUAGE, localize
from . import CourseProfile

SYSTEM_PROMPT = localize("""\
You are helping build Anki flashcards from a {target} course for an ABSOLUTE BEGINNER, taught in {spoken}. You will \
receive raw lesson audio ({explain} explanation with {target} words and phrases embedded). Your job is extraction, not \
transcription output.

Extract EVERYTHING introduced for the first time: letters, sounds, classroom instructions, single words, phrases and \
grammar patterns. Do not filter for importance. Do not create a card for pure review of something already taught \
(the instructor refers back to an earlier lesson or only repeats it); when new material is introduced by contrast \
with something known, extract only the new side.

Categories (use exactly these values for `category`):
- "vocabulary": a word or phrase and its {explain} meaning.
- "classroom_language": a phrase used to run the class itself.
- "phonetics": a letter, letter combination or sound rule; `meaning` is how it is pronounced, `example` 1-2 words \
  that show it if the instructor gave any.
- "grammar": a pattern or rule; `term` names the pattern concretely, not just "grammar".

Rules:
- `term`: the {target} word, phrase, letter or pattern name, correctly spelled.
- `meaning`: concise {explain} explanation, matching how the instructor explained it.
- `example`: optional, a real example from the audio.
- `notes`: optional, useful extra information the instructor gave; leave empty rather than inventing it.
- One card per distinct new item.
""")

PROFILE = CourseProfile(
    id="example_audio",
    deck_name=f"{TARGET_LANGUAGE}::Beginner",
    input_mode="audio",
    system_prompt=SYSTEM_PROMPT,
    note_type=f"{TARGET_LANGUAGE} Beginner (TTS)",
    tts_voice="en-US-BrianNeural",
)
