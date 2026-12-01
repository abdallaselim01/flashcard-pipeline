"""
Fetches lesson content for a YouTube lesson: either text captions
(fetch_transcript) or raw audio (fetch_audio), depending on the course's
input_mode.

Must run on the user's own machine (residential IP). YouTube actively
blocks scraping from datacenter/cloud IPs, so this will NOT work if you
try to run it on a rented server or most CI runners.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import time
import json
from dataclasses import dataclass
from pathlib import Path

import imageio_ffmpeg

from .disposal import discard, new_scratch_dir, scratch_dir


# Observed after a burst of several lessons processed back-to-back in the
# same session (e.g. the 12th video of a run, right after 11 succeeded):
# YouTube starts returning HTTP 429 (Too Many Requests) for the subtitle/
# timedtext endpoint specifically, even though the video page itself still
# loads fine. This is a rate limit, not a real failure -- retrying
# immediately just gets another 429, so the backoff needs to be long enough
# to actually clear (a couple of minutes), not a quick 1-2s retry.
_RETRY_DELAYS_SECONDS = (60, 150, 300)


# yt-dlp of THIS interpreter (the project's own .venv), never whatever "yt-dlp" happens to be on PATH
_YT_DLP = (sys.executable, "-B", "-m", "yt_dlp")


def _js_runtime_args() -> list[str]:
    """yt-dlp needs a JavaScript runtime to solve YouTube's challenges (only deno is
    enabled by default). Node is already installed on this machine, so opt into it
    when present; return [] (harmless) if it is not on PATH."""
    return ["--js-runtimes", "node"] if shutil.which("node") else []


def _run_yt_dlp(cmd: list[str], log, done=None) -> subprocess.CompletedProcess:
    """Runs yt-dlp, backing off on HTTP 429. `done` (optional) is a callable that says whether
    the output we actually wanted already exists: yt-dlp exits non-zero when ANY request of the
    command is rate-limited, even when the file we need was written before that, so success is
    judged by the file, not by the exit code."""
    proc = subprocess.run(cmd, capture_output=True, text=True)
    for attempt, delay in enumerate(_RETRY_DELAYS_SECONDS, start=1):
        if proc.returncode == 0 or "429" not in proc.stderr or (done is not None and done()):
            return proc
        log(
            f"  ⏳ YouTube rate-limited this request (HTTP 429) -- waiting "
            f"{delay}s before retry {attempt}/{len(_RETRY_DELAYS_SECONDS)} ..."
        )
        time.sleep(delay)
        proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc


@dataclass
class TranscriptResult:
    video_id: str
    title: str
    raw_text: str  # flattened, timestamp-free transcript text
    upload_ts: int | None = None  # YouTube upload time (epoch s) -- defines course order


@dataclass
class AudioResult:
    video_id: str
    title: str
    audio_path: Path
    _tmp_dir: Path  # scratch folder: cleanup() moves it to the Recycle Bin
    upload_ts: int | None = None
    duration: float | None = None  # seconds, from yt-dlp metadata (used to sanity-check a transcript's coverage)

    def cleanup(self) -> None:
        discard(self._tmp_dir)


def extract_video_id(url: str) -> str:
    patterns = [
        r"(?:v=|/)([0-9A-Za-z_-]{11}).*",
        r"youtu\.be/([0-9A-Za-z_-]{11})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    raise ValueError(f"Could not extract a video id from: {url}")


def _clean_watch_url(video_id: str) -> str:
    """A bare, minimal watch URL with no playlist/tracking params. Bookmarklet
    URLs from a video opened inside a playlist include `&list=...&index=N`,
    which was observed to make yt-dlp noticeably slower and less reliable --
    a real run against a playlist-context URL took 136s and ultimately
    failed outright (repeated YouTube bot-detection retries: "No supported
    JavaScript runtime", "no impersonate target available"), while the same
    video via a clean watch URL is the normal, fast, reliable path. We
    already parse out the bare video_id for filenames anyway, so passing
    yt-dlp a reconstructed clean URL instead of the raw (possibly
    playlist-decorated) one costs nothing and removes this variable
    entirely."""
    return f"https://www.youtube.com/watch?v={video_id}"


def _vtt_to_text(vtt_path: Path) -> str:
    """Strip VTT timing/markup, collapse to plain text, drop consecutive dupes
    (auto-captions repeat the rolling line across cues)."""
    lines = vtt_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    text_lines: list[str] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if line.startswith("WEBVTT") or line.startswith("Kind:") or line.startswith("Language:"):
            continue
        if "-->" in line:
            continue
        if re.match(r"^\d+$", line):
            continue
        # strip inline vtt tags like <00:00:01.000><c>word</c>
        line = re.sub(r"<[^>]+>", "", line)
        if not line:
            continue
        if text_lines and text_lines[-1] == line:
            continue
        text_lines.append(line)
    return "\n".join(text_lines)


def fetch_transcript(url: str, lang_priority: tuple[str, ...] = ("ar-orig", "ar"), log=lambda s: None) -> TranscriptResult:
    # Only Arabic tracks: this course's captions already contain the
    # code-switched English speech baked in (see README). Requesting an
    # extra "en" track added a request that regularly got 429-rate-limited
    # by YouTube, which failed the whole command even though the Arabic
    # tracks had already succeeded -- so it's dropped entirely, not just
    # deprioritized.
    video_id = extract_video_id(url)
    clean_url = _clean_watch_url(video_id)

    with scratch_dir("captions_") as tmpdir:
        tmp = Path(tmpdir)
        out_tmpl = str(tmp / "%(id)s.%(ext)s")

        # ROOT CAUSE of the recurring "stuck on HTTP 429" failures: all languages used to be
        # requested in ONE yt-dlp command ("ar-orig,ar"). YouTube serves the first track fine and
        # rate-limits the second; yt-dlp then exits non-zero, the old code threw away the
        # perfectly good first track and re-ran the WHOLE command (player API calls + both tracks
        # again) over and over, which only prolonged the rate limit. Now: one track per command,
        # in priority order, and a track that was written counts as success whatever the exit code.
        proc = None
        chosen_lang = None
        for lang in lang_priority:
            cmd = [
                *_YT_DLP,
                *_js_runtime_args(),
                "--skip-download",
                "--write-auto-sub",
                "--write-sub",
                "--sub-langs", lang,
                "--sub-format", "vtt",
                "--write-info-json",  # metadata to a file -- unlike --dump-json this does NOT imply --simulate, so subtitle writing still happens
                "-o", out_tmpl,
                clean_url,
            ]
            have = lambda lang=lang: bool(list(tmp.glob(f"{video_id}*.{lang}.vtt")))
            proc = _run_yt_dlp(cmd, log, done=have)
            if have():
                chosen_lang = lang
                break
        if chosen_lang is None and proc is not None and proc.returncode != 0:
            raise RuntimeError(
                f"yt-dlp failed for {clean_url}.\n"
                f"stderr:\n{proc.stderr}\n\n"
                "Common causes: no internet, video is private/region-locked, "
                "or yt-dlp needs updating (`pip install -U yt-dlp`)."
            )

        info_files = list(tmp.glob(f"{video_id}*.info.json"))
        title = video_id
        upload_ts = None
        if info_files:
            meta = json.loads(info_files[0].read_text(encoding="utf-8"))
            title = meta.get("title", video_id)
            upload_ts = meta.get("timestamp")

        vtt_files = sorted(tmp.glob(f"{video_id}*.vtt"))
        if not vtt_files:
            raise RuntimeError(
                f"No subtitles found for {video_id}. This lesson may have no "
                "captions (manual or auto-generated) available."
            )

        # Prefer in lang_priority order
        chosen = None
        for lang in lang_priority:
            for f in vtt_files:
                if f".{lang}." in f.name:
                    chosen = f
                    break
            if chosen:
                break
        chosen = chosen or vtt_files[0]

        text = _vtt_to_text(chosen)
        return TranscriptResult(video_id=video_id, title=title, raw_text=text, upload_ts=upload_ts)


def fetch_audio(url: str, log=lambda s: None) -> AudioResult:
    """Downloads best-quality audio only (no video) and converts it to mp3
    via a bundled ffmpeg binary (imageio_ffmpeg -- no system-wide ffmpeg
    install required). Caller must call .cleanup() on the result when done
    to remove the temp files (they aren't auto-deleted like
    tempfile.TemporaryDirectory would, since the file needs to outlive this
    function call for the caller to upload it)."""
    video_id = extract_video_id(url)
    clean_url = _clean_watch_url(video_id)
    tmp_dir = new_scratch_dir("audio_")
    out_tmpl = str(tmp_dir / "%(id)s.%(ext)s")

    cmd = [
        *_YT_DLP,
        *_js_runtime_args(),
        "-f", "bestaudio",
        "--write-info-json",
        "-o", out_tmpl,
        clean_url,
    ]
    proc = _run_yt_dlp(cmd, log)
    if proc.returncode != 0:
        discard(tmp_dir)
        raise RuntimeError(
            f"yt-dlp audio download failed for {clean_url}.\nstderr:\n{proc.stderr}"
        )

    info_files = list(tmp_dir.glob(f"{video_id}*.info.json"))
    title = video_id
    upload_ts = None
    duration = None
    if info_files:
        meta = json.loads(info_files[0].read_text(encoding="utf-8"))
        title = meta.get("title", video_id)
        upload_ts = meta.get("timestamp")
        duration = meta.get("duration")

    raw_audio_files = [
        f for f in tmp_dir.glob(f"{video_id}.*")
        if f.suffix not in (".json",)
    ]
    if not raw_audio_files:
        discard(tmp_dir)
        raise RuntimeError(f"yt-dlp reported success but no audio file was found for {video_id}.")

    raw_audio = raw_audio_files[0]
    mp3_path = tmp_dir / f"{video_id}.mp3"
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    conv = subprocess.run(
        [ffmpeg_exe, "-y", "-i", str(raw_audio), "-vn", "-acodec", "libmp3lame", "-b:a", "64k", str(mp3_path)],
        capture_output=True,
    )
    if conv.returncode != 0 or not mp3_path.exists():
        discard(tmp_dir)
        raise RuntimeError(f"ffmpeg conversion to mp3 failed: {conv.stderr.decode(errors='replace')[:500]}")

    return AudioResult(video_id=video_id, title=title, audio_path=mp3_path, _tmp_dir=tmp_dir, upload_ts=upload_ts, duration=duration)
