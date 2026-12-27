"""
Persistent local archive of every lesson's raw content (transcript text for
captions-based courses, the audio file itself for audio-based courses),
keyed by (course_id, video_id) in a single SQLite database.

Why this exists: until now, nothing tracked which lessons had already been
processed or preserved their original fetched content -- if a transcript or
downloaded audio was ever needed again (e.g. to backfill a new feature like
the story card onto old lessons, or to re-extract with an improved prompt
later), the only option was re-fetching from YouTube from scratch, which
depends on the video still being available/unchanged there. This module
makes every lesson's raw content permanently retrievable locally, cheaply,
regardless of what happens to it on YouTube afterward.

SQLite (Python's stdlib, no new dependency) was chosen over one file per
lesson specifically because the ask was for something queryable (revisit lessons later) -- a single database file supports listing/filtering by
course, date, etc. without scanning a folder of loose files.
"""
from __future__ import annotations
from . import settings

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "transcripts.db"
# Where lesson audio files are kept (data/audio_archive/<course_id>/<video_id>.mp3, with a .json
# sidecar of title/duration/upload time) -- see lesson_audio.py for the reuse rules.
AUDIO_ARCHIVE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "audio_archive"


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lessons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id TEXT NOT NULL,
            video_id TEXT NOT NULL,
            url TEXT NOT NULL,
            title TEXT,
            content_type TEXT NOT NULL,   -- 'captions', 'audio' or 'audio_transcript'
            transcript_text TEXT,          -- the text the pipeline works from (captions-mode and audio_transcript lessons)
            audio_archive_path TEXT,       -- populated for audio-mode lessons
            fetched_at TEXT NOT NULL,
            UNIQUE(course_id, video_id)
        )
        """
    )
    # Migration: upload time (epoch seconds, from yt-dlp's info.json) is the
    # authoritative course order -- processing order is NOT (lessons get
    # processed out of sequence). Added later, so older DBs lack the column.
    cols = [r[1] for r in conn.execute("PRAGMA table_info(lessons)")]
    if "upload_ts" not in cols:
        conn.execute("ALTER TABLE lessons ADD COLUMN upload_ts INTEGER")
        conn.commit()
    # Migration: audio-transcript lessons. `transcript_text` keeps meaning "the text the pipeline
    # works from"; when that text comes from the audio, the YouTube captions it replaces are kept
    # in `captions_text` (never destroyed -- the archive's whole point is that raw content stays
    # retrievable), the timestamped original in `transcript_timed` (so a doubtful line can be
    # checked against the audio at that second) and the producer in `transcript_source`.
    for col in ("captions_text", "transcript_timed", "transcript_source", "transcript_fingerprint"):
        if col not in cols:
            conn.execute(f"ALTER TABLE lessons ADD COLUMN {col} TEXT")
    conn.execute(
        "UPDATE lessons SET captions_text = transcript_text "
        "WHERE content_type = 'captions' AND captions_text IS NULL AND transcript_text IS NOT NULL"
    )
    conn.commit()
    return conn


@dataclass
class ArchivedLesson:
    course_id: str
    video_id: str
    url: str
    title: str
    content_type: str
    transcript_text: str | None
    audio_archive_path: str | None
    fetched_at: str
    upload_ts: int | None = None
    captions_text: str | None = None
    transcript_timed: str | None = None
    transcript_source: str | None = None
    # Fingerprint of the transcription prompt and API settings that produced `transcript_text` (see
    # audio_transcript.transcript_fingerprint). NULL = made before prompts were tracked: treated as stale.
    transcript_fingerprint: str | None = None


_COLUMNS = (
    "course_id, video_id, url, title, content_type, transcript_text, audio_archive_path, fetched_at, upload_ts, "
    "captions_text, transcript_timed, transcript_source, transcript_fingerprint"
)


def save_lesson(
    course_id: str,
    video_id: str,
    url: str,
    title: str,
    content_type: str,
    transcript_text: str | None = None,
    audio_archive_path: str | None = None,
    upload_ts: int | None = None,
    captions_text: str | None = None,
    transcript_timed: str | None = None,
    transcript_source: str | None = None,
    transcript_fingerprint: str | None = None,
) -> None:
    """Insert or update (by course_id+video_id) the archived record for one
    lesson. Safe to call every time a lesson is fetched, including
    re-processing the same lesson later -- it just refreshes the record
    rather than creating a duplicate. Previously archived captions are kept
    when a later save does not supply new ones."""
    conn = _connect()
    with conn:
        conn.execute(
            """
            INSERT INTO lessons
                (course_id, video_id, url, title, content_type, transcript_text, audio_archive_path, fetched_at, upload_ts,
                 captions_text, transcript_timed, transcript_source, transcript_fingerprint)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(course_id, video_id) DO UPDATE SET
                url=excluded.url,
                title=excluded.title,
                content_type=excluded.content_type,
                transcript_text=excluded.transcript_text,
                audio_archive_path=excluded.audio_archive_path,
                fetched_at=excluded.fetched_at,
                upload_ts=COALESCE(excluded.upload_ts, lessons.upload_ts),
                captions_text=COALESCE(excluded.captions_text, lessons.captions_text),
                transcript_timed=excluded.transcript_timed,
                transcript_source=excluded.transcript_source,
                -- the same text keeps its fingerprint when a caller saves without one; new text takes the new one
                transcript_fingerprint=CASE WHEN excluded.transcript_text IS lessons.transcript_text
                    THEN COALESCE(excluded.transcript_fingerprint, lessons.transcript_fingerprint)
                    ELSE excluded.transcript_fingerprint END
            """,
            (course_id, video_id, url, title, content_type, transcript_text, audio_archive_path,
             datetime.now().isoformat(), upload_ts, captions_text, transcript_timed, transcript_source,
             transcript_fingerprint),
        )
    conn.close()


def get_lesson(course_id: str, video_id: str) -> ArchivedLesson | None:
    conn = _connect()
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM lessons WHERE course_id=? AND video_id=?",
        (course_id, video_id),
    ).fetchone()
    conn.close()
    return ArchivedLesson(*row) if row else None


def list_lessons(course_id: str | None = None) -> list[ArchivedLesson]:
    conn = _connect()
    query = f"SELECT {_COLUMNS} FROM lessons"
    params: tuple = ()
    if course_id:
        query += " WHERE course_id=?"
        params = (course_id,)
    query += " ORDER BY fetched_at"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [ArchivedLesson(*r) for r in rows]


# ---------------------------------------------------------------------------
# Lesson order / cycles (used for tagging cards and for the "day 7" review)
# ---------------------------------------------------------------------------
CYCLE_SIZE = settings.get("lessons.cycle_size")  # new lessons before each review day (settings.json)


def cycle_of(lesson_no: int) -> int:
    """The 1-based cycle that a 1-based lesson number belongs to. The one place the lesson -> cycle arithmetic lives."""
    return (lesson_no - 1) // CYCLE_SIZE + 1


def cycle_lessons(cycle_no: int) -> range:
    """The lesson numbers of one cycle, first to last."""
    return range((cycle_no - 1) * CYCLE_SIZE + 1, cycle_no * CYCLE_SIZE + 1)


def ends_cycle(lesson_no: int) -> bool:
    """True for the last lesson of a cycle: the one whose push completes it."""
    return lesson_no == cycle_lessons(cycle_of(lesson_no))[-1]


def completed_cycles(lesson_count: int) -> int:
    """How many whole cycles this many lessons make."""
    return lesson_count // CYCLE_SIZE


def ordered_lessons(course_id: str) -> list[ArchivedLesson]:
    """Lessons in COURSE order: by YouTube upload time (lessons w/o a known
    upload time sort last, by fetch time)."""
    lessons = list_lessons(course_id)
    return sorted(lessons, key=lambda l: (l.upload_ts is None, l.upload_ts or 0, l.fetched_at))


def lesson_numbers(course_id: str) -> dict[str, tuple[int, int]]:
    """video_id -> (lesson_no, cycle_no), both 1-based. Numbering is the rank among archived lessons, so it moves when an
    OLDER lesson is archived later or CYCLE_SIZE changes: the lesson/cycle tags on cards are refreshed from it after
    every push (tagsync.py)."""
    return {l.video_id: (i, cycle_of(i)) for i, l in enumerate(ordered_lessons(course_id), start=1)}


def lesson_position(course_id: str, video_id: str) -> tuple[int, int] | None:
    """(lesson_no, cycle_no), both 1-based, or None if the lesson isn't archived."""
    return lesson_numbers(course_id).get(video_id)


def lesson_tags(course_id: str, video_id: str) -> list[str]:
    pos = lesson_position(course_id, video_id)
    tags = [f"vid_{video_id}"]
    if pos:
        tags += [f"lesson_{pos[0]:02d}", f"cycle_{pos[1]:02d}"]
    return tags
