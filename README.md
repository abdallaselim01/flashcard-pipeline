# Video Lessons → Anki Flashcard Pipeline

[![tests](https://github.com/abdallaselim01/flashcard-pipeline/actions/workflows/tests.yml/badge.svg)](https://github.com/abdallaselim01/flashcard-pipeline/actions/workflows/tests.yml)

Turns a finished video lesson of a language course into Anki flashcards, automatically.
Click one bookmark after finishing a lesson: the pipeline fetches the lesson, has Gemini extract what
should become flashcards, verifies the result with deterministic checks, and pushes the new cards
straight into Anki (launching it if it is closed) with pronunciation audio and a sync.

It is a **template you adapt**: set the language your lessons teach, describe your course in a profile, and keep the
same engineering around it. The explanation language defaults to Arabic and is a setting
(`EXPLANATION_LANGUAGE`); the example courses and test fixtures are written in Arabic. Start with [docs/CUSTOMIZE.md](docs/CUSTOMIZE.md).

> **Disclaimer.** Personal-study tooling. It downloads lesson audio/captions with `yt-dlp` for your own
> use; respect the licence and terms of whatever content you point it at. No course content is included
> in this repository.

## Highlights

- **One click**: a browser bookmarklet talks to a local listener; cards appear in Anki and sync to AnkiWeb.
- **Audio-based transcripts**: lesson audio is archived once and transcribed verbatim by Gemini behind a
  deterministic quality gate (no silent fallback to bad captions).
- **Model does judgement, code does verification**: every AI verdict is accepted only together with evidence
  that code can check (e.g. a quoted excerpt must literally exist in the transcript).
- **Resilient model gateway**: ordered model chain, per-model cool-downs from the server's own `retryDelay`,
  optional fallback API key, transparent request cache so replays cost no model calls.
- **Cycle reviews**: every N lessons a self-contained offline HTML review sheet is generated (stories to
  re-read, grammar rules, pattern practice, a writing task with AI correction), with daily reminders.
- **Operations**: verified Anki backups, retention, a health check that repairs what it can, scheduled
  tasks, a single-run lock, and a supervised listener that restarts itself.
- **Tested**: a pytest suite that never reaches a model or your real deck.

![The status page, shown with sample data](docs/screenshots/status.png)

## How a lesson becomes cards

```mermaid
flowchart LR
    A[Bookmarklet click] --> B[Local listener on 127.0.0.1]
    B --> C[Download lesson audio once]
    C --> D[Gemini transcript and quality gate]
    D --> E[Extract vocabulary and rules]
    E --> F[Code verifies every claim against the transcript]
    F --> G[Completeness and recall checks]
    G --> H[Cards pushed to Anki via AnkiConnect]
    H --> I[Pronunciation audio and AnkiWeb sync]
    G -. taught words missing a card .-> J[Marked incomplete and replayed later]
```

A card looks like this (illustrative example, not real output):

| Field | Content |
|---|---|
| Front | `throw out` |
| Back | the meaning in the explanation language, copied from the transcript; an example sentence; optional note |
| Audio | embedded pronunciation clip |
| Tags | lesson and cycle tags, plus the item category |

The bookmarklet only sends the lesson URL to the local listener (`127.0.0.1`). Everything else happens on
your machine in `pipeline.process_lesson`:

1. `lesson_audio.ensure_audio` downloads the lesson audio once into `data/audio_archive/<course>/`.
2. `audio_transcript.transcribe_audio` has Gemini transcribe it verbatim with timestamps. A quality gate
   (`check_transcript`) rejects truncated, padded, sparse or empty results and the next model in the chain is
   tried; if none passes, the lesson fails visibly.
3. The accepted transcript is stored in `data/transcripts.db`.
4. Extraction, a vocabulary completeness check, proofreading, one verification stage, a recall check
   (a log warning naming taught words that no card accounts for), then the cards.
5. A stage that cannot reach a model is retried (chain restart after 3 / 6 / 12 minutes). A lesson that still
   ends with taught words missing a card is reported **incomplete**, marked in `data/incomplete/`, and replayed
   automatically later (cheap: earlier model answers are cached).

Because audio and transcript are saved, a retry, a second click or
`python -m flashcards.cli replay <video_id> [course]` never downloads or transcribes twice.

### Design rule: who does what

Whatever a model does better than code is left to the model; whatever code does better is left to code.
Code: exact string identity, term matching, dedup, retries, cool-downs, backups, Anki writes. Model: every
linguistic judgement, extraction, proofreading, completeness. One mechanism (`gateway.call_chain`: each model
once, straight on to the next, loud when all fail) serves every stage. A 429 that names its reset time takes
that model (on that key) out of the chain until then; a closed quota on every key raises `QuotaExhausted`
and the run stops instead of waiting.

Example (`meaning_repair.py`): a teacher often says a word's Arabic more than once (a teaching statement and
the running translation of a story sentence). The model only *lists and classifies* the statements; code
verifies every excerpt, ranks them, takes the first and **copies the words from the transcript itself**, so a
model never writes the card text unless it declares a change of form (tense/number).

## Why it runs on your machine

YouTube blocks scraping from datacenter/cloud IPs. Run this on a normal residential connection, not a VPS.

## Setup

1. **Python 3.11+** (tested on 3.11 and 3.15 on Windows). In this folder:
   `python -m venv .venv` then `.venv\Scripts\pip install -e .` (or `-e ".[dev]"` to get the test tools).
   `requirements.lock` records the exact versions tested. The supervisor and scheduled tasks use `.venv` when present.
2. **Anki desktop** + the **AnkiConnect** add-on (code `2055492159`). Anki does not need to be open: the
   pipeline launches it and waits for it (`ensure_anki_running`). Sign in to AnkiWeb in Anki once so the
   automatic sync works.
3. **Gemini API key**: https://aistudio.google.com/apikey. `python scripts/list_models.py` shows which models
   your account can use; the chain lives in `src/flashcards/models.py`.
4. Copy `.env.example` to `.env`, set `TARGET_LANGUAGE` and `EXPLANATION_LANGUAGE`, and fill in `GEMINI_API_KEY` (optionally `GEMINI_API_KEY_FALLBACK`, used
   only while the primary key's daily quota is closed on every model). `.env` is never committed.
5. Set up the one-click trigger (below).

Batch sizes, retries and timeouts are in `settings.json`: see [docs/configuration.md](docs/configuration.md).

## One-click trigger (bookmarklets)

The listener runs silently in the background (`start_listener_silent.vbs` → `run_listener_supervised.bat`,
which restarts it whenever it exits) and logs to `listener.log`. A Startup shortcut to the `.vbs` starts it
at login; the `FlashcardListenerGuard` task checks it every few minutes.

Create one browser bookmark per course, with this URL (replace `COURSE_ID`):

```
javascript:(function(){fetch('http://127.0.0.1:8934/process?url='+encodeURIComponent(location.href)+'&course=COURSE_ID').then(r=>r.text()).then(t=>alert(t)).catch(e=>alert('Listener not running? '+e));})();
```

The listener only answers this machine's own pages (loopback Host and a YouTube Origin, or a review sheet
opened from disk); any other website gets 403.

## Manual CLI

```bash
python -m flashcards.cli "https://youtu.be/VIDEO_ID" [course_id]   # one lesson
python -m flashcards.cli replay <video_id> [course_id]            # again, from the saved audio
python -m flashcards.cli review <cycle_no> [course_id]            # build a cycle's review sheet
python -m flashcards.cli retag [course_id]                        # refresh lesson/cycle tags
python -m flashcards.cli wipe [course_id] [--yes]                 # back up, then delete the course's cards and audio
python -m flashcards.cli status [course_id]                       # read-only: archive, cards, quota, listener
```

## Course profiles

Each course is a `CourseProfile` in `src/flashcards/courses/` (deck, input mode, prompt, note type, TTS
voice) and gets its own deck, note type and bookmarklet. They are deliberately **not** merged or auto-routed:
different instructors need differently analysed prompts, and a shared deck would let cross-course dedup
silently drop legitimately different cards.

| Example profile | Input | Notes |
|---|---|---|
| `example_course` | audio → Gemini transcript | every feature on: announced sections, vocabulary, story, grammar rules, differences |
| `example_audio` | audio direct | absolute-beginner course; everything introduced for the first time becomes a card |
| `example_captions` | captions | one focused topic per lesson, usable auto-captions |

To add your own course follow [docs/CUSTOMIZE.md](docs/CUSTOMIZE.md) and test it end to end on a real lesson.

## Pronunciation audio

Audio is generated with `edge-tts` (no API key) and embedded in the card (`[sound:...]`), not via Anki's
`{{tts}}` tag, so it works on any device with no voice pack. Do not add a `{{tts}}` tag next to the embedded
audio: devices with a voice would read the raw markup aloud.

## Scheduled tasks

`python scripts/register_tasks.py` creates every Windows Scheduled Task the project uses from the table in
`src/flashcards/tasks.py`, with the same settings for all of them: runs as you, also on battery, catches up
after a missed start, at local wall-clock times. The tasks: cycle-review reminder and voice-note processing
(daily), the weekly voice prompt (Friday), collection backup and yt-dlp update (Sunday), the library update (checked daily, one update a week: only stable releases at least 3 days old, kept only when `pip check`, the imports and the whole test suite pass, otherwise the previous versions are put back), the deck health check (daily: it repairs what a script can, then shows a toast only if something is left),
the listener guard (at logon and every 5 minutes), the hourly health check (`scripts/health_check.py`: restarts the listener,
re-registers or re-enables these tasks, and checks disk space, API keys, model failures and `data/transcripts.db`; it shows a toast only for what is still wrong), and `scripts/task_watch.py` (daily), which shows a toast when any of them is missing, overdue or failed.

## Cleanup after a wipe

Lesson/cycle tags, review sheets and reminders follow what is in Anki by themselves; after
`python -m flashcards.cli wipe` nothing else needs cleaning (the wipe itself clears the course's incomplete-markers and sends its
extraction snapshots to the Recycle Bin).

## Automatic retry

A lesson that failed or was cut off is run again by the listener: after 5, 10, 20, 40 minutes, then hourly (`retry` in `settings.json`),
for up to `max_attempts` attempts that reached Google (five times as many runs in all). Nothing is sent while the quota is closed.
Running the lesson by hand after it was given up starts the count again.

## One lock, retention, tests

- **One run at a time** (`flashcards/runlock.py`): a lesson being processed, the health check's self-repair, the `--apply` scripts and the
  yt-dlp update each hold one OS file lock (`data/.run.lock`) for their whole run, so two of them never edit the same Anki notes or
  upgrade yt-dlp under a download. The lock dies with its process, a script started by a holder passes through, and a script that
  waits longer than 45 minutes exits with code 75 ("busy") instead of hanging.
- **The listener only answers this machine's own pages** (`listener.check_request`): loopback Host, and an Origin of YouTube (the
  bookmarklets) -- or a review sheet opened from disk that carries this install's secret token, for `/correct` and `/reviewed`. Any other website gets 403.
- **Logs**: each scheduled task writes its own `logs/tasks/<script>.log` (rotated at 1 MB); each lesson run writes its audit folder
  under `logs/<course>/`.
- **Retention** (`flashcards/retention.py`, applied by the weekly backup task): 8 weekly Anki backups, 3 code snapshots, 10 operation
  backups (and older than 60 days), the last 40 run logs (and older than 30 days), the last 10 audit reports, and stored model answers
  that no model in the current chain could ever serve (older than 14 days). Everything else goes to the Recycle Bin, never a permanent delete.
- **Backups are verified**: Anki keeps its collection under an exclusive lock while it is open (no other program can read it, so
  SQLite's online backup API is not an option), so the files are copied and the COPY is then made self-contained (its `-wal` folded
  in) and must pass `quick_check`; a copy that caught Anki mid-write is simply taken again. The weekly task checks the result a second
  time and reports "NOT verified" instead of success if it fails. The media folder is not part of it -- the audio is regenerated
  from the card text by the pipeline (`scripts/fill_missing_audio.py`).
- **Tests**: `python -m pytest` runs everything (the standalone `tests/check_*.py` scripts run through `tests/test_script_checks.py`);
  it never reaches a model or the real deck. `tests/check_formatting.py` is the exception: it reads the live deck.

## Known limitations

- Auto-captions of code-switched speech can be noisy: use an audio mode when captions are poor.
- Gemini free-tier model availability shifts; re-run `scripts/list_models.py` if the chain fails.
- Mixed right-to-left + Latin text relies on explicit `dir="ltr"` isolation spans (`anki.py`).
- Caching is by exact request: changing a prompt or API setting re-asks the affected answers, by design.
- Windows-oriented (scheduled tasks, toasts, launchers).

## Security and privacy

- API keys live only in `.env`, which is git-ignored. Never paste a key into an issue or a commit; if one leaks,
  revoke it and create a new one.
- The listener binds to `127.0.0.1` and rejects requests from any other origin.
- Audio, transcripts, backups and logs stay on your machine (`data/`, `logs/`, `backups/`, all git-ignored).
- Lesson audio and text are sent to Google's Gemini API for processing: check the data terms of your API plan.

## License

MIT, see [LICENSE](LICENSE).

## Architecture

See [docs/architecture.md](docs/architecture.md).
