# Make it yours

This pipeline is a template: the structure (fetch, transcribe, extract, verify in code, push to Anki) stays, and you
describe your own courses.

## 1. Languages (`.env`)

| Setting | Meaning |
|---|---|
| `TARGET_LANGUAGE` | The language your lessons teach. Any Latin-script language. Default: `English`. |
| `EXPLANATION_LANGUAGE` | The language your teacher explains in. Default: `Arabic`. |
| `EXPLANATION_DIALECT` | Optional dialect of that language, for example `Levantine`. Empty means plain. |

These fill the prompts, deck names and note types, and set the card layout direction (`src/flashcards/languages.py`).

For a language other than Arabic, you can also set its cue words (comma-separated). They help the code list the places
where a word is taught; without them that finder is quieter and the models carry more of the work.

| Setting | Example for English |
|---|---|
| `EXPLANATION_MEANS_CUES` | `means` |
| `EXPLANATION_CALLED_CUES` | `is called` |
| `EXPLANATION_WORD_LABEL` | `the word` |
| `EXPLANATION_OR_WORD` | `or` (default) |
| `EXPLANATION_NOTE_LABEL` | `Note` (default) |

What to expect:

- Arabic is the language this pipeline was built and used with. Other languages are covered by automated tests of the
  settings, not by real lessons: try one lesson and review the cards.
- A language written in Latin letters (French, Spanish ...) cannot be told apart from the target by its letters, so the
  candidate finder is less precise.
- The example course prompts are written for Arabic-explained lessons. Rewrite yours (next section).
- Changing the language after cards exist does not restyle or translate them.
- `scripts/audit_cards.py`, a one-time repair tool for existing cards, works with Arabic only.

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
