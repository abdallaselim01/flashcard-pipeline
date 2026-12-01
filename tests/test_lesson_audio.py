"""Reuse rules of lesson_audio: the audio and the accepted transcript are saved the moment they exist
and never produced twice. Runs against a real temporary SQLite archive and real files; only the
network (yt-dlp download, Gemini transcription) is replaced."""
from types import SimpleNamespace

import pytest

from flashcards import archive, lesson_audio
from flashcards.audio_transcript import TimedLine, TranscriptionError, TranscriptionResult
from flashcards.courses import get_course

URL = "https://www.youtube.com/watch?v=abc123DEF45"
VID = "abc123DEF45"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(archive, "AUDIO_ARCHIVE_DIR", tmp_path / "audio")
    calls = SimpleNamespace(downloads=0, transcriptions=0, models=[])

    def fake_fetch_audio(url, log=None):
        calls.downloads += 1
        src = tmp_path / f"dl{calls.downloads}.mp3"
        src.write_bytes(b"ID3 fake audio")
        return SimpleNamespace(video_id=VID, title="Lesson Title", audio_path=src, duration=1200.0,
                               upload_ts=1700000000, cleanup=lambda: src.unlink(missing_ok=True))

    outcomes = []  # per transcription: a text, or an exception to raise

    def fake_transcribe(path, duration=None, lesson_title="", models=None, log=print):
        calls.transcriptions += 1
        assert duration == 1200.0 and lesson_title == "Lesson Title"
        calls.audio_seen = path
        out = outcomes.pop(0) if outcomes else f"transcript {calls.transcriptions}"
        if isinstance(out, Exception):
            raise out
        return TranscriptionResult(text=out, timed=f"[00:01] {out}", model="m", lines=[TimedLine(1, out)])

    monkeypatch.setattr(lesson_audio, "fetch_audio", fake_fetch_audio)
    monkeypatch.setattr(lesson_audio, "transcribe_audio", fake_transcribe)
    calls.outcomes = outcomes
    return calls


COURSE = get_course("example_course")


def test_first_run_downloads_once_archives_the_audio_and_saves_the_transcript(env, tmp_path):
    src = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    assert (src.video_id, src.title, src.transcript_text) == (VID, "Lesson Title", "transcript 1")
    assert (env.downloads, env.transcriptions) == (1, 1)                    # a fresh download + transcription, not a reuse
    audio = tmp_path / "audio" / "example_course" / f"{VID}.mp3"
    assert audio.read_bytes() == b"ID3 fake audio" and env.audio_seen == str(audio)  # transcribed from the archived copy
    rec = archive.get_lesson("example_course", VID)
    assert (rec.content_type, rec.transcript_text, rec.audio_archive_path) == ("audio_transcript", "transcript 1", str(audio))
    assert rec.transcript_timed == "[00:01] transcript 1" and rec.transcript_source == "gemini-audio:m"
    assert rec.upload_ts == 1700000000


def test_a_later_attempt_reuses_the_saved_transcript_with_no_download_and_no_model_call(env):
    lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    again = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    assert again.transcript_text == "transcript 1"
    assert (env.downloads, env.transcriptions) == (1, 1)


def test_a_failed_transcription_keeps_the_audio_so_the_retry_does_not_download_again(env, tmp_path):
    env.outcomes.append(TranscriptionError("no model produced an acceptable transcript"))
    with pytest.raises(TranscriptionError):
        lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    assert (tmp_path / "audio" / "example_course" / f"{VID}.mp3").exists()   # kept for the retry
    assert archive.get_lesson("example_course", VID) is None                  # no half-filled "lesson" row

    src = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)  # the retry
    assert src.transcript_text == "transcript 2"
    assert (env.downloads, env.transcriptions) == (1, 2)                    # downloaded once, transcribed twice


def test_force_retranscribes_from_the_archived_audio_without_downloading(env):
    lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    fresh = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None, force=True)
    assert fresh.transcript_text == "transcript 2"
    assert archive.get_lesson("example_course", VID).transcript_text == "transcript 2"
    assert (env.downloads, env.transcriptions) == (1, 2)


def test_a_lesson_archived_from_captions_is_not_reused_and_its_captions_are_kept(env):
    archive.save_lesson("example_course", VID, URL, "Lesson Title", "captions", transcript_text="garbled captions")
    src = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    assert src.transcript_text == "transcript 1"       # the captions are not "an audio transcript"
    assert env.transcriptions == 1                      # so the model transcribed the audio (nothing was reused)
    rec = archive.get_lesson("example_course", VID)
    assert rec.transcript_text == "transcript 1" and rec.content_type == "audio_transcript"
    assert rec.captions_text == "garbled captions"                          # the old raw content is never destroyed


def test_audio_archived_by_an_older_code_path_without_a_sidecar_is_reused(env, tmp_path, monkeypatch):
    audio = tmp_path / "audio" / "example_course" / f"{VID}.mp3"
    audio.parent.mkdir(parents=True)
    audio.write_bytes(b"old audio")
    archive.save_lesson("example_course", VID, URL, "Lesson Title", "audio", audio_archive_path=str(audio), upload_ts=5)

    seen = {}

    def transcribe_without_duration(path, duration=None, lesson_title="", models=None, log=print):
        seen.update(path=path, duration=duration, title=lesson_title)  # such a file has no known duration
        return TranscriptionResult(text="from old audio", timed="[00:01] x", model="m", lines=[TimedLine(1, "x")])

    monkeypatch.setattr(lesson_audio, "transcribe_audio", transcribe_without_duration)
    src = lesson_audio.ensure_transcript(COURSE, URL, log=lambda *_: None)
    assert src.transcript_text == "from old audio" and env.downloads == 0
    assert seen == {"path": str(audio), "duration": None, "title": "Lesson Title"}


def test_the_migration_keeps_existing_captions_in_their_own_column(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE lessons (course_id TEXT, video_id TEXT, url TEXT, title TEXT, content_type TEXT NOT NULL,
                    transcript_text TEXT, audio_archive_path TEXT, fetched_at TEXT, upload_ts INTEGER,
                    PRIMARY KEY (course_id, video_id))""")
    conn.execute("INSERT INTO lessons VALUES ('c','v','u','t','captions','old captions',NULL,'now',NULL)")
    conn.execute("INSERT INTO lessons VALUES ('c','a','u','t','audio',NULL,'x.mp3','now',NULL)")
    conn.commit(); conn.close()
    monkeypatch.setattr(archive, "DB_PATH", db)
    assert archive.get_lesson("c", "v").captions_text == "old captions"     # copied, original untouched
    assert archive.get_lesson("c", "v").transcript_text == "old captions"
    assert archive.get_lesson("c", "a").captions_text is None
