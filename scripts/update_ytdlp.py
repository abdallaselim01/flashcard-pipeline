"""Weekly: brings yt-dlp up to date. YouTube changes often, and an old yt-dlp is the usual reason a download or a caption fetch
suddenly fails.

Only yt-dlp and its challenge-solver scripts (yt-dlp-ejs) are upgraded (pip is a declared dependency for this): google-genai stays at the version the code was tested with (a major-version jump can change the API) and
curl_cffi is pinned in requirements.txt to the range yt-dlp supports. transcript.py runs yt-dlp as a command, so a new version is
used by the very next lesson -- the listener needs no restart. After an upgrade the new version is checked (it must import with its YouTube
extractor and answer --version); a version that does not start is rolled back at once. The log names the old version, so a release
that starts but misbehaves is one command to undo:  python -m pip install yt-dlp==<old version>
"""
from __future__ import annotations

import sys

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")

import subprocess
from importlib import metadata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from flashcards.notify import send_toast  # noqa: E402

_QUIET = {"capture_output": True, "text": True, "creationflags": subprocess.CREATE_NO_WINDOW}


def _installed_version(run) -> str:
    return run([sys.executable, "-c", "import importlib.metadata as m; print(m.version('yt-dlp'))"], **_QUIET).stdout.strip()


def update(run=subprocess.run):
    """(version before, version after, the pip process)."""
    before = _installed_version(run)
    done = run([sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp", "yt-dlp-ejs"], **_QUIET)
    return before, _installed_version(run), done


def works(run=subprocess.run) -> bool:
    """Does the installed yt-dlp start at all? Imports it with its YouTube extractor (the part every release can break at import time)
    and asks it for its version, exactly as transcript.py calls it. Makes no request to YouTube."""
    probe = run([sys.executable, "-B", "-c", "import yt_dlp; from yt_dlp.extractor import youtube; print(yt_dlp.version.__version__)"], **_QUIET)
    cli = run([sys.executable, "-B", "-m", "yt_dlp", "--version"], **_QUIET)
    return probe.returncode == 0 and cli.returncode == 0 and bool(cli.stdout.strip())


def roll_back(before: str, run=subprocess.run, ejs_before: str = "") -> bool:
    """Puts the previous yt-dlp back; True when it works again."""
    pins = [f"yt-dlp=={before}"] + ([f"yt-dlp-ejs=={ejs_before}"] if ejs_before else [])
    run([sys.executable, "-m", "pip", "install", *pins], **_QUIET)
    return works(run)


def main() -> int:
    ejs_before = metadata.version("yt-dlp-ejs")
    before, after, done = update()
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        print("pip could not upgrade yt-dlp:\n" + "\n".join(tail))
        send_toast("yt-dlp update FAILED", "pip could not upgrade yt-dlp, see logs/tasks/update_ytdlp.log.", ok=False, log=print)
        return 1
    if after != before:
        if not works():
            # a release that does not even start would break every lesson until someone notices: undo it now
            restored = before and roll_back(before, ejs_before=ejs_before)
            message = (f"yt-dlp {after} does not start; " + (f"rolled back to {before}." if restored else f"ROLL-BACK TO {before} FAILED -- run: python -m pip install yt-dlp=={before}"))
            print(message)
            send_toast("yt-dlp update rejected", message, ok=False, log=print)
            return 1
        message = f"yt-dlp updated {before} -> {after} (checked: it starts). To undo: python -m pip install yt-dlp=={before}"
        print(message)
        send_toast("yt-dlp updated", message, ok=True, log=print)
    else:
        print(f"yt-dlp is up to date ({after}).")
    return 0


if __name__ == "__main__":
    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("update_ytdlp", main, enabled=True))
