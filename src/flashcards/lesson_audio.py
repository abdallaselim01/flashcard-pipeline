"""
The durable source material of an audio-transcript lesson: the lesson AUDIO and the verified
TRANSCRIPT made from it, both kept on disk so no retry ever has to repeat finished work.

Every stage that can fail is expensive to repeat -- the download (YouTube rate-limits repeated
downloads), the transcription (minutes of model time, and the strong models are often at
capacity). So each stage's output is saved the moment it exists and reused afterwards:

    ensure_audio       downloaded once -> data/audio_archive/<course>/<video>.mp3 (+ a .json
                       sidecar with the title / duration / upload time), written BEFORE the
                       transcription starts; later attempts reuse it without touching YouTube.
    ensure_transcript  (reuse only while the transcription prompt and the API settings are unchanged: their fingerprint is stored
                       with the transcript; a different one re-transcribes from the archived audio)
                       the transcript that passed the quality gate is saved in the lesson
                       archive (archive.py) immediately; a later attempt (outer retry, the
                       bookmarklet clicked again, `replay`) reuses it with no download and no
                       model call. `force=True` re-transcribes from the archived audio (still no
                       download), e.g. to try a better model.

The audio sits on disk and is only described by the archive once its transcript is accepted, so a
lesson whose transcription never succeeded leaves no half-filled row that could be mistaken for a
processed lesson (the archive's rows drive lesson numbering and cycles).

This is the single code path used by pipeline.process_lesson, pipeline.replay_lesson and the
backfill script, so the reuse rules cannot drift apart.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from . import archive
from .audio_transcript import transcribe_audio, transcript_fingerprint
from .courses import CourseProfile
from .transcript import extract_video_id, fetch_audio


@dataclass
class LessonSource:
    video_id: str
    title: str
    upload_ts: int | None
    transcript_text: str


def audio_path_for(course_id: str, video_id: str) -> Path:
    return archive.AUDIO_ARCHIVE_DIR / course_id / f"{video_id}.mp3"


def _sidecar(audio_path: Path) -> Path:
    return audio_path.with_suffix(".json")


def _load_meta(audio_path: Path) -> dict:
    try:
        return json.loads(_sidecar(audio_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_archived_audio(video_id: str, course_id: str | None = None) -> Path | None:
    """The archived audio of a video wherever it lives: this course's own folder first, then any other
    course's. A video's audio is stored ONCE, whichever course asks for it -- a second copy is a mistake."""
    candidates = [audio_path_for(course_id, video_id)] if course_id else []
    if archive.AUDIO_ARCHIVE_DIR.exists():
        candidates += sorted(archive.AUDIO_ARCHIVE_DIR.glob(f"*/{video_id}.mp3"))
    for p in candidates:
        if p.exists() and p.stat().st_size > 0:
            return p
    return None


def is_current(rec) -> bool:
    """True when the archived record holds an audio transcript made by the CURRENT transcription prompt and API settings
    (so it can be used as is). A transcript with no fingerprint predates the tracking: stale."""
    return bool(rec and rec.content_type == "audio_transcript" and rec.transcript_text
                and rec.transcript_fingerprint == transcript_fingerprint())


def ensure_audio(course: CourseProfile, url: str, log=print) -> tuple[Path, dict]:
    """The lesson's audio on disk plus its metadata ({title, duration, upload_ts, url}),
    downloading it only if it is not already archived -- in this course's folder or any other's."""
    video_id = extract_video_id(url)
    path = audio_path_for(course.id, video_id)           # where a NEW download is stored
    existing = find_archived_audio(video_id, course.id)
    if existing:
        path = existing
        meta = _load_meta(path)
        if not meta:  # audio archived by an older code path: recover what the archive knows
            rec = archive.get_lesson(course.id, video_id)
            meta = {"title": rec.title if rec else video_id, "duration": None,
                    "upload_ts": rec.upload_ts if rec else None, "url": url}
        where = "" if path.parent.name == course.id else f" [kept once, in {path.parent.name}]"
        log(f"  Using archived audio ({path.stat().st_size / 1e6:.1f} MB){where} -- no download needed.")
        return path, meta

    log(f"\u2192 Downloading audio for {url} ...")
    audio = fetch_audio(url, log=log)
    try:
        meta = {"video_id": audio.video_id, "title": audio.title, "duration": audio.duration,
                "upload_ts": getattr(audio, "upload_ts", None), "url": url}
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".mp3.part")
        shutil.copy(audio.audio_path, part)
        os.replace(part, path)  # never leave a half-copied file that later looks archived
        _sidecar(path).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    finally:
        audio.cleanup()
    log(f"  Audio archived: {path}")
    return path, meta


def ensure_transcript(course: CourseProfile, url: str, log=print, force: bool = False) -> LessonSource:
    """The verified transcript of a lesson, produced at most once: reused from the archive when it
    exists (unless `force`), otherwise transcribed from the (archived) audio and saved at once.
    Raises audio_transcript.TranscriptionError when no model yields an acceptable transcript."""
    video_id = extract_video_id(url)
    rec = archive.get_lesson(course.id, video_id)
    if rec and not force and is_current(rec):
        log(f"  Using archived transcript ({len(rec.transcript_text)} chars, {rec.transcript_source}) "
            "-- no download, no transcription needed.")
        return LessonSource(video_id, rec.title, rec.upload_ts, rec.transcript_text)

    if rec and rec.content_type == "audio_transcript" and rec.transcript_text and not force:
        log("  The saved transcript was made with a different transcription prompt or API settings (or before they were "
            "tracked) -- transcribing again from the archived audio (no download).")
    audio_path, meta = ensure_audio(course, url, log)
    title = meta.get("title") or (rec.title if rec else video_id)
    log(f"  Lesson: {title}")
    log("\u2192 Transcribing the audio with Gemini ...")
    result = transcribe_audio(str(audio_path), duration=meta.get("duration"), lesson_title=title, log=log)
    log(f"  Transcript: {len(result.lines)} lines, {len(result.text)} chars (model {result.model})")
    upload_ts = meta.get("upload_ts")
    archive.save_lesson(
        course.id, video_id, url, title, "audio_transcript",
        transcript_text=result.text, audio_archive_path=str(audio_path), upload_ts=upload_ts,
        transcript_timed=result.timed, transcript_source=f"gemini-audio:{result.model}",
        transcript_fingerprint=transcript_fingerprint(),
    )
    return LessonSource(video_id, title, upload_ts, result.text)
