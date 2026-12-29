"""One lock for everything that changes the deck or the tools the pipeline runs on.

A lesson being processed, the health check's self-repair, the audit/fix scripts and the yt-dlp updater all read cards, think for a
while (a model call, a download) and then write. Two of them at once is a read-modify-write race on the same Anki notes (the rule
cards are cumulative single notes), or a pip upgrade of yt-dlp under a running download. So each of them holds this lock for its
whole run:

  * it is an OS file lock (msvcrt) on data/.run.lock, so it dies with the process: a crash can never leave it stuck;
  * it is re-entrant inside a process (replay_lesson calls itself; the listener's threads queue behind one another);
  * a child process started by a holder (the health check runs the repair scripts) inherits FLASHCARDS_RUNLOCK_HELD and passes
    straight through instead of waiting on its own parent;
  * a waiter says who it waits for, and gives up after `timeout` seconds with RunLockBusy rather than hanging for ever.
"""
from __future__ import annotations
from . import settings

import contextlib
import functools
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

LOCK_PATH = Path(__file__).resolve().parent.parent.parent / "data" / ".run.lock"
HELD_ENV = "FLASHCARDS_RUNLOCK_HELD"
DEFAULT_TIMEOUT_SECONDS = settings.get("runlock.timeout_seconds")
EX_TEMPFAIL = 75  # exit code of a script that gave up because another run held the lock

_thread_lock = threading.RLock()
_depth = 0


class RunLockBusy(RuntimeError):
    """Another run held the lock for the whole waiting time."""


def _try_lock(fh) -> bool:
    import msvcrt

    fh.seek(0)
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return True
    except OSError:
        return False


def _unlock(fh) -> None:
    import msvcrt

    fh.seek(0)
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def holder() -> str:
    """Who holds the lock now, as 'owner (pid N, since HH:MM:SS)'; '' when nobody does or it cannot be read."""
    try:
        with open(LOCK_PATH, "rb") as fh:
            fh.seek(1)
            info = json.loads(fh.read().decode("utf-8") or "{}")
        return f"{info['owner']} (pid {info['pid']}, since {info['since']})" if info else ""
    except Exception:  # noqa: BLE001 - only for the waiting message
        return ""


def busy() -> str:
    """Who holds the lock right now ("" when free). Never waits, not even behind a thread of this process that is waiting for it."""
    if not LOCK_PATH.exists():
        return ""
    with open(LOCK_PATH, "r+b") as fh:
        if _try_lock(fh):
            _unlock(fh)
            return ""
    return holder() or "another run"


@contextlib.contextmanager
def run_lock(owner: str, timeout: float = DEFAULT_TIMEOUT_SECONDS, log=print, enabled: bool = True):
    """Hold the project's run lock for the body. `enabled=False` makes it a no-op (a dry run that only reads)."""
    global _depth
    if not enabled or os.environ.get(HELD_ENV):
        yield
        return
    with _thread_lock:
        if _depth:
            _depth += 1
            try:
                yield
            finally:
                _depth -= 1
            return
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        LOCK_PATH.touch(exist_ok=True)
        fh = open(LOCK_PATH, "r+b")
        deadline = time.monotonic() + timeout
        announced = False
        while not _try_lock(fh):
            if time.monotonic() >= deadline:
                who = holder()
                fh.close()
                raise RunLockBusy(f"{owner}: the run lock stayed held for {timeout:.0f}s" + (f" by {who}" if who else ""))
            if not announced:
                log(f"[run-lock] {owner} waits for {holder() or 'another run'} ...")
                announced = True
            time.sleep(2)
        if announced:
            log(f"[run-lock] {owner} got the lock")
        fh.seek(1)
        fh.write(json.dumps({"owner": owner, "pid": os.getpid(), "since": datetime.now().strftime("%H:%M:%S")}).encode("utf-8"))
        fh.truncate()
        fh.flush()
        os.environ[HELD_ENV] = str(os.getpid())
        _depth = 1
        try:
            yield
        finally:
            _depth = 0
            os.environ.pop(HELD_ENV, None)
            try:
                fh.seek(1)
                fh.truncate()
                fh.flush()
            except OSError:
                pass
            _unlock(fh)
            fh.close()


def serialized(owner: str, timeout: float = DEFAULT_TIMEOUT_SECONDS):
    """Decorator: the function runs under run_lock(owner)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with run_lock(owner, timeout=timeout):
                return fn(*args, **kwargs)
        return wrapper
    return deco


def run_locked_main(owner: str, main, enabled: bool = True, timeout: float = 2700.0) -> int:
    """For a script's `if __name__ == "__main__"`: runs main() under the lock and returns its exit code. When another run keeps the
    lock longer than `timeout`, says so and returns EX_TEMPFAIL (75) instead of waiting for ever."""
    try:
        with run_lock(owner, timeout=timeout, enabled=enabled):
            return int(main() or 0)
    except RunLockBusy as e:
        print(f"skipped: {e}", flush=True)
        return EX_TEMPFAIL
