"""Daily check, weekly update: brings every library of the project to the newest STABLE release, the safe way.

Two lanes. yt-dlp (YouTube breaks old versions) is upgraded on every run with no minimum age, and rolled back if it does not
start. The rest of this description is the weekly lane: everything else in requirements.txt and its dependencies (google-genai, pydantic, requests, edge-tts, imageio-ffmpeg, curl_cffi, pytest ...).

WHICH VERSION. pip picks the newest release that satisfies the ranges written in requirements.txt (those ranges stay: for example
curl_cffi must remain in the range yt-dlp supports), never a pre-release (pip's default), and only a release that is at least
MIN_AGE (3 days) old (--uploaded-prior-to): a brand-new release is the one most likely to be pulled again. Dependencies of the
libraries are brought up too (--upgrade-strategy eager).

WHEN IT IS KEPT. The upgrade is done in the project's own .venv, under the same run lock as a lesson or the yt-dlp update (a library
must not change under a running download), and it stays only when all of these pass:
  1. `pip check` finds no broken requirement;
  2. every library the code needs imports;
  3. the whole test suite passes.
Any failure puts the exact previous versions back (backups/libs_<time>/freeze_before.txt is the record of them) and tells you with a
toast. A plan that failed once is not tried again until a newer release changes it.

THE RUNTIME TOO (no administrator rights needed): in the same run `uv self update` brings uv itself up, and `uv python upgrade X.Y` brings the
Python patch release the .venv is built on (3.15.3 -> 3.15.4; the .venv follows through uv's minor-version link, the old patch stays installed
beside it). A runtime change goes through the same checks (pip check, imports, the whole test suite); it cannot be rolled back by pip, so a
failure there is reported with a toast and the run stops. Node, git and gh are system-wide installs: they need an administrator (see the
project's scripts for that part).

AFTER A SUCCESS requirements.lock is rewritten (committed in the local git repository, nothing is pushed) and the listener is stopped:
its supervisor starts it again within seconds, on the new libraries. Nothing is shown when all goes well; the log is
logs/tasks/update_libs.log.

The scheduled task runs daily (a PC that sleeps through one day still catches up); the work itself happens once the last success is
CHECK_EVERY_DAYS old. Exit codes: 0 = done or nothing to do, 1 = the update failed and was rolled back, 75 = a lesson held the lock.
"""
from __future__ import annotations

import sys

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")

import hashlib
import json
import re
import subprocess
from datetime import datetime, timedelta
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flashcards import runtime as pinned  # noqa: E402
from flashcards.notify import send_toast  # noqa: E402
from flashcards.runlock import run_locked_main  # noqa: E402

MIN_AGE = "P3D"                       # a release must be at least 3 days old
CHECK_EVERY_DAYS = 6
STATE_PATH = ROOT / "data" / "libs_update_state.json"
TMP_DIR = ROOT / "data" / "tmp"
BACKUPS = ROOT / "backups"
LOCK_FILE = ROOT / "requirements.lock"
OWN_PACKAGE = "flashcards"            # the project itself (editable install): not a library to pin
IMPORTS = ("google.genai", "yt_dlp", "pydantic", "requests", "dotenv", "imageio_ffmpeg", "edge_tts", "curl_cffi", "flashcards")
PYTEST_TIMEOUT_SECONDS = 1800
PIP_TIMEOUT_SECONDS = 900
_QUIET = {"capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace", "creationflags": subprocess.CREATE_NO_WINDOW}


# ---------------------------------------------------------------- pure helpers
def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def lock_lines(installed: list[dict]) -> list[str]:
    """requirements.lock: `name==version`, names normalized, sorted, without the project's own package."""
    return sorted(f"{normalize(p['name'])}=={p['version']}" for p in installed if normalize(p["name"]) != normalize(OWN_PACKAGE))


def plan_from_report(report: dict) -> list[str]:
    """`name==version` of what pip would install, from `pip install --dry-run --report`."""
    plan = []
    for item in report.get("install", []):
        meta = item.get("metadata", {})
        if meta.get("name") and meta.get("version") and normalize(meta["name"]) != normalize(OWN_PACKAGE):
            plan.append(f"{normalize(meta['name'])}=={meta['version']}")
    return sorted(plan)


def plan_signature(plan: list[str]) -> str:
    return hashlib.sha256("\n".join(plan).encode()).hexdigest()[:16]


def due(state: dict, now: datetime) -> bool:
    """True when the last success is old enough for another check."""
    last = state.get("last_success")
    return not last or now - datetime.fromisoformat(last) >= timedelta(days=CHECK_EVERY_DAYS)


# ---------------------------------------------------------------- state
def read_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


# ---------------------------------------------------------------- pip, tests, git
def python_exe() -> str:
    """The console interpreter next to the running one (the scheduled task runs under pythonw.exe)."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def run(args: list, timeout: float, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=str(ROOT), timeout=timeout, **{**_QUIET, **kw})


def pip(*args: str, timeout: float = PIP_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    return run([python_exe(), "-m", "pip", *args, "--disable-pip-version-check", "--no-input"], timeout)


def pip_install_args(*extra: str) -> list[str]:
    return ["install", "--upgrade", "--upgrade-strategy", "eager", "-r", str(ROOT / "requirements.txt"),
            "--uploaded-prior-to", MIN_AGE, *extra]


def installed() -> list[dict]:
    out = pip("list", "--format=json")
    return json.loads(out.stdout) if out.returncode == 0 else []


def plan() -> tuple[list[str] | None, str]:
    """What an upgrade would install, or None when pip could not work it out (no network ...)."""
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    report = TMP_DIR / "libs_plan.json"
    report.unlink(missing_ok=True)
    done = pip(*pip_install_args("--dry-run", "--quiet", "--report", str(report)))
    if done.returncode != 0 or not report.exists():
        return None, (done.stderr or done.stdout).strip()[-400:]
    try:
        return plan_from_report(json.loads(report.read_text(encoding="utf-8"))), ""
    finally:
        report.unlink(missing_ok=True)


# one tiny real call: the tests cannot see the service or the client library drifting apart
_LIVE_CALL = ("import sys; sys.path.insert(0, 'src'); "
              "from flashcards.config import load_env; load_env(); "
              "from flashcards import gateway, models; "
              "gateway._real_client().models.generate_content(model=models.get_chain(skip_cooling=False)[0], contents='Reply with OK')")
_BUSY = re.compile(r"429|500|502|503|504|RESOURCE_EXHAUSTED|UNAVAILABLE|DEADLINE|[Tt]imeout|ConnectError|ConnectionError|getaddrinfo|is not set")


def live_check() -> tuple[bool, str]:
    """(ok, what failed). A busy, rate limited or unreachable service says nothing about the libraries, so it passes."""
    r = run([python_exe(), "-B", "-c", _LIVE_CALL], 300)
    text = (r.stderr or r.stdout or "").strip()
    if r.returncode == 0 or _BUSY.search(text[-600:]):
        return True, ""
    return False, "live call: " + text[-300:]


def checks() -> tuple[bool, str]:
    """pip check, the imports, then the whole test suite. (ok, what failed)"""
    bad = pip("check")
    if bad.returncode != 0:
        return False, "pip check: " + (bad.stdout or bad.stderr).strip()[-300:]
    probe = run([python_exe(), "-B", "-c", "import " + ", ".join(IMPORTS)], 120)
    if probe.returncode != 0:
        return False, "import: " + (probe.stderr or probe.stdout).strip()[-300:]
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    tests = run([python_exe(), "-B", "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", f"--basetemp={TMP_DIR / 'pytest_libs'}"],
                PYTEST_TIMEOUT_SECONDS)
    if tests.returncode != 0:
        return False, "tests: " + "\n".join(tests.stdout.strip().splitlines()[-6:])
    return live_check()


def roll_back(freeze_file: Path) -> bool:
    """Puts the exact previous versions back; True when pip check and the imports pass again."""
    pip("install", "--no-deps", "-r", str(freeze_file))
    return pip("check").returncode == 0 and run([python_exe(), "-B", "-c", "import " + ", ".join(IMPORTS)], 120).returncode == 0


def write_lock(lines: list[str]) -> bool:
    """Rewrites requirements.lock (CRLF, like the file was); True when it changed."""
    text = "\r\n".join(lines) + "\r\n"
    try:
        if LOCK_FILE.read_bytes().decode("utf-8") == text:
            return False
    except OSError:
        pass
    LOCK_FILE.write_bytes(text.encode("utf-8"))
    return True


def commit_lock(note: str) -> None:
    """Commits requirements.lock in the local repository (never pushes). A project without git just skips this."""
    try:
        run(["git", "add", "requirements.lock"], 60)
        run(["git", "-c", "user.name=Library updater", "-c", "user.email=updater@localhost", "commit", "-q", "-m",
             f"Automatic library update: {note}", "--", "requirements.lock"], 60)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"git commit skipped: {e}")


def _uv() -> str | None:
    import shutil
    return shutil.which("uv") or next((str(p) for p in (Path.home() / ".local" / "bin" / "uv.exe",) if p.exists()), None)


def _python_version() -> str:
    done = run([python_exe(), "-c", "import platform; print(platform.python_version())"], 60)
    return done.stdout.strip() if done.returncode == 0 else "?"


_previous_cfg: list[str] = []


def roll_back_runtime() -> None:
    """Puts the previous pyvenv.cfg back when the new patch release failed the checks."""
    if _previous_cfg:
        pinned.write_cfg(ROOT / ".venv", _previous_cfg.pop())


def update_runtime() -> list[str]:
    """uv itself and the Python patch release of the .venv, both without administrator rights. Returns what changed
    (["uv 0.14.0 -> 0.14.1", "python 3.15.3 -> 3.15.4"]); empty when nothing changed, uv is missing or the network is."""
    uv = _uv()
    if not uv:
        return []
    changes = []
    try:
        before = run([uv, "--version"], 60).stdout.split()[1:2]
        run([uv, "self", "update"], 300)
        after = run([uv, "--version"], 60).stdout.split()[1:2]
        if before and after and before != after:
            changes.append(f"uv {before[0]} -> {after[0]}")
        run([uv, "python", "upgrade", f"{sys.version_info.major}.{sys.version_info.minor}"], 900)     # installs; .venv stays pinned
        target = pinned.newer_patch(ROOT / ".venv")
        if target:
            py_before = _python_version()
            previous = pinned.pin(ROOT / ".venv", target)
            py_after = _python_version()
            if py_after == ".".join(map(str, pinned.version_of(target))):
                _previous_cfg.append(previous)
                if py_before != py_after:
                    changes.append(f"python {py_before} -> {py_after}")
            else:
                pinned.write_cfg(ROOT / ".venv", previous)
                print(f"runtime pin did not take effect (got {py_after}): put back")
    except (OSError, subprocess.SubprocessError) as e:
        print(f"runtime update skipped: {e}")
    return changes


def restart_listener() -> None:
    """Stops the listener; run_listener_supervised.bat starts it again within seconds, on the new libraries."""
    script = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'flashcards\\.listener' } "
              "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force }")
    run(["powershell", "-NoProfile", "-Command", script], 60)


# ---------------------------------------------------------------- the urgent lane: yt-dlp
# YouTube changes often, and an old yt-dlp is the usual reason a download or a caption fetch suddenly fails: these two are
# brought up on every run, with no minimum age. transcript.py runs yt-dlp as a command, so the listener needs no restart.
URGENT = ("yt-dlp", "yt-dlp-ejs")


def _installed_version(runner) -> str:
    return runner([python_exe(), "-c", "import importlib.metadata as m; print(m.version('yt-dlp'))"], **_QUIET).stdout.strip()


def upgrade_urgent(runner=subprocess.run):
    """(version before, version after, the pip process)."""
    before = _installed_version(runner)
    done = runner([python_exe(), "-m", "pip", "install", "--upgrade", *URGENT], **_QUIET)
    return before, _installed_version(runner), done


def works(runner=subprocess.run) -> bool:
    """Does the installed yt-dlp start at all? Imports it with its YouTube extractor (the part every release can break at
    import time) and asks it for its version, as transcript.py calls it. Makes no request to YouTube."""
    probe = runner([python_exe(), "-B", "-c", "import yt_dlp; from yt_dlp.extractor import youtube; print(yt_dlp.version.__version__)"], **_QUIET)
    cli = runner([python_exe(), "-B", "-m", "yt_dlp", "--version"], **_QUIET)
    return probe.returncode == 0 and cli.returncode == 0 and bool(cli.stdout.strip())


def roll_back_urgent(before: str, runner=subprocess.run, ejs_before: str = "") -> bool:
    """Puts the previous yt-dlp back; True when it works again."""
    pins = [f"yt-dlp=={before}"] + ([f"yt-dlp-ejs=={ejs_before}"] if ejs_before else [])
    runner([python_exe(), "-m", "pip", "install", *pins], **_QUIET)
    return works(runner)


def update_urgent() -> int:
    ejs_before = metadata.version("yt-dlp-ejs")
    before, after, done = upgrade_urgent()
    if done.returncode != 0:
        tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
        print("pip could not upgrade yt-dlp:\n" + "\n".join(tail))
        send_toast("yt-dlp update FAILED", "pip could not upgrade yt-dlp, see logs/tasks/update_libs.log.", ok=False, log=print)
        return 1
    if after == before:
        print(f"yt-dlp is up to date ({after}).")
        return 0
    if not works():
        # a release that does not even start would break every lesson until someone notices: undo it now
        restored = before and roll_back_urgent(before, ejs_before=ejs_before)
        message = f"yt-dlp {after} does not start; " + (
            f"rolled back to {before}." if restored else f"ROLL-BACK TO {before} FAILED -- run: python -m pip install yt-dlp=={before}")
        print(message)
        send_toast("yt-dlp update rejected", message, ok=False, log=print)
        return 1
    if write_lock(lock_lines(installed())):
        commit_lock(f"yt-dlp {after}")
    message = f"yt-dlp updated {before} -> {after} (checked: it starts). To undo: python -m pip install yt-dlp=={before}"
    print(message)
    send_toast("yt-dlp updated", message, ok=True, log=print)
    return 0


# ---------------------------------------------------------------- the whole run
def main(now: datetime | None = None) -> int:
    urgent = update_urgent()
    return update_libraries(now) or urgent


def update_libraries(now: datetime | None = None) -> int:
    now = now or datetime.now()
    state = read_state()
    if not due(state, now):
        print(f"nothing to do: last successful check {state['last_success']}")
        return 0
    runtime = update_runtime()
    if runtime:
        print(f"runtime updated: {', '.join(runtime)}")
        ok, reason = checks()                           # before any library change, so that a failure names the right cause
        if not ok:
            roll_back_runtime()
            print(f"FAILED after the runtime update ({', '.join(runtime)}), Python pin put back: {reason}")
            write_state({**state, "last_result": "runtime update failed the checks"})
            send_toast("Flashcard runtime: checks FAILED after the update", f"{', '.join(runtime)}: {reason.splitlines()[0][:140]}", ok=False, log=print)
            return 1
    wanted, why = plan()
    if wanted is None:
        print(f"could not work out an update (no network?): {why}")
        if runtime:                                     # the runtime did change: it must still be verified
            wanted = []
        else:
            return 0                                    # not a failure of the system; tomorrow's run tries again
    if not wanted and not runtime:
        print("all libraries are on the newest stable release (at least 3 days old)")
        write_state({**state, "last_success": now.isoformat(timespec="seconds"), "last_result": "up to date"})
        return 0
    if not wanted:                                      # only the runtime changed: same checks, nothing for pip to undo
        write_state({**state, "last_success": now.isoformat(timespec="seconds"), "last_result": f"runtime {', '.join(runtime)}"})
        print("runtime verified; restarting the listener")
        restart_listener()
        return 0
    signature = plan_signature(wanted)
    if state.get("failed_plan") == signature:
        print(f"this update failed before and nothing newer exists: {', '.join(wanted)}")
        return 0

    folder = BACKUPS / f"libs_{now:%Y%m%d_%H%M%S}"
    folder.mkdir(parents=True, exist_ok=True)
    freeze = folder / "freeze_before.txt"
    before = installed()
    freeze.write_text("\n".join(f"{p['name']}=={p['version']}" for p in before if normalize(p["name"]) != normalize(OWN_PACKAGE)) + "\n",
                      encoding="utf-8")
    print(f"updating {len(wanted)} libraries: {', '.join(wanted)}")
    done = pip(*pip_install_args())
    ok, reason = (True, "") if done.returncode == 0 else (False, "pip install: " + (done.stderr or done.stdout).strip()[-300:])
    if ok:
        ok, reason = checks()
    if not ok:
        back = roll_back(freeze)
        print(f"FAILED, {'rolled back' if back else 'ROLLBACK ALSO FAILED'}: {reason}")
        write_state({**state, "failed_plan": signature, "last_result": "rolled back" if back else "rollback failed"})
        send_toast("Flashcard libraries: update undone" if back else "Flashcard libraries: update FAILED and rollback failed",
                   f"{', '.join(wanted[:4])}{' ...' if len(wanted) > 4 else ''}: {reason.splitlines()[0][:140]}", ok=False, log=print)
        return 1

    changed = write_lock(lock_lines(installed()))
    if changed:
        commit_lock(", ".join(wanted[:6]) + (" ..." if len(wanted) > 6 else ""))
    state.pop("failed_plan", None)
    write_state({**state, "last_success": now.isoformat(timespec="seconds"), "last_result": f"updated {len(wanted)}"})
    print(f"updated and verified: {', '.join(wanted)}; restarting the listener")
    restart_listener()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_locked_main("update_libs", main))
