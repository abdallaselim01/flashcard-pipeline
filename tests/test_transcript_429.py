"""Regression test for the recurring 'stuck on HTTP 429' failure: yt-dlp exits non-zero when ANY
request of a command is rate-limited, even if the subtitle track we need was already written.
The track that was written must count as success (no retry loop, no failure)."""
import subprocess

from flashcards import transcript

VTT = "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nمرحبا بكم في الدرس\n"


def test_written_track_counts_as_success_even_if_yt_dlp_reports_429(monkeypatch):
    calls = []

    def fake_run(cmd, capture_output=True, text=True):
        calls.append(cmd)
        out_tmpl = cmd[cmd.index("-o") + 1]
        lang = cmd[cmd.index("--sub-langs") + 1]
        base = out_tmpl.replace("%(id)s.%(ext)s", "")
        if lang == "ar-orig":
            with open(f"{base}SAMPLEvid01.ar-orig.vtt", "w", encoding="utf-8") as f:
                f.write(VTT)
        with open(f"{base}SAMPLEvid01.info.json", "w", encoding="utf-8") as f:
            f.write('{"title": "t", "timestamp": 1}')
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="ERROR: HTTP Error 429: Too Many Requests")

    def no_sleep(_):
        raise AssertionError("must not back off when the wanted track already exists")

    monkeypatch.setattr(transcript.subprocess, "run", fake_run)
    monkeypatch.setattr(transcript.time, "sleep", no_sleep)

    result = transcript.fetch_transcript("https://www.youtube.com/watch?v=SAMPLEvid01")
    assert "مرحبا" in result.raw_text
    assert len(calls) == 1                                   # one language per command, first track won
    assert calls[0][calls[0].index("--sub-langs") + 1] == "ar-orig"
