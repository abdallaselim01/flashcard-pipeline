# Make it yours

This pipeline is a template: the structure (fetch, transcribe, extract, verify in code, push to Anki) stays, and you
describe your own courses.

## 1. Languages (`.env`)

| Setting | Meaning |
|---|---|
| `TARGET_LANGUAGE` | The language your lessons teach. Any Latin-script language. Default: `English`. |
| `EXPLANATION_DIALECT` | Optional dialect of the explanation language, for example `Levantine`. Empty means plain Arabic. |

These fill the prompts, deck names and note types (`src/flashcards/languages.py`).

The explanation language is Arabic: right-to-left card layout, the Arabic spelling checks, the vocabulary candidate
finder and many prompt examples assume it. To explain in another language, adapt `anki.py` (layout),
`arabic_check.py`, `arabic_recheck.py`, `candidates.py` and the Arabic examples inside the prompts.

## 2. Courses (`src/flashcards/courses/`)

Start from the example closest to your source material:

| Example | Use it when | Input |
|---|---|---|
| `example_course.py` | lessons have announced sections and captions are poor | audio, transcribed first |
| `example_audio.py` | short lessons, no usable captions | audio sent directly |
| `example_captions.py` | the auto-captions are good | captions |

1. Watch 2 or 3 lessons and note how the instructor announces things. Do not assume it matches an example.
2. Copy the file, give it a new `id` and `deck_name`, and rewrite the prompt for your lessons.
3. If your lessons announce sections aloud, put the exact spoken phrases in `announced_sections` (and in the prompt).
4. Register it in `courses/__init__.py` and, if it should be the default, set `DEFAULT_COURSE_ID`.
5. Add a bookmarklet with `&course=<id>` (see the README).

The examples are starting points: test one real lesson before trusting the cards.

## 3. Voices

`python scripts/voice_picker.py en-GB` (any locale) lets you listen and choose; put the name in `tts_voice`.
`python scripts/speed_picker.py <voice>` tries speech rates. Single-letter pronunciation fallbacks live in
`tts.py` (`_LETTER_NAMES_BY_LOCALE`): add a table for your locale if your course teaches an alphabet.

## 4. Study rhythm and models

- Lessons per review cycle: `CYCLE_SIZE` in `src/flashcards/archive.py`.
- Model order: `src/flashcards/models.py` (or `GEMINI_MODELS` in `.env`).
- Scheduled task times: `src/flashcards/tasks.py`, then `python scripts/register_tasks.py`.
