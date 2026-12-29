#!/usr/bin/env python3
"""
Local HTTP listener for the one-click bookmarklet trigger.

Run this once (`python -m flashcards.listener`) and leave it running in the
background. Click the bookmarklet (see README.md) on a finished lesson's
YouTube tab and it POSTs the current URL here, which kicks off the same
pipeline as the CLI in a background thread.

Why a local listener + bookmarklet instead of a full browser extension:
a Chrome extension can't launch a local Python process directly (sandboxed
for security) -- it would need this same kind of local listener anyway,
plus a native-messaging host to talk to it, plus logic to detect "the video
actually finished" reliably. The bookmarklet gets 95% of the convenience
(one click, no copy-paste) for a fraction of the moving parts. Revisit a
real extension only if the one-click step itself becomes the friction.

Also serves POST /correct: the review page's ("Check") writing-correction
button (see review.py) fetches this locally rather than needing its own
server -- the listener is already running in the background at all times,
so no extra process is needed just for this.
"""
from __future__ import annotations
from . import settings, stays

import atexit
import errno
import json
import os
import queue
import re
import secrets
import subprocess
import sys
import traceback
from datetime import datetime
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from .config import LISTENER_HOST, LISTENER_PORT, describe_keys, load_env
from .models import get_chain
from .redact import redact

from .pipeline import process_lesson
from .transcript import extract_video_id
from .notify import send_toast
from .courses import DEFAULT_COURSE_ID, get_course
from .production import correct_writing, correct_pattern_writing
from . import dashboard
from . import review_state
from . import review_token

PORT = LISTENER_PORT

# Exit code of a listener that finds its port already taken by another listener. run_listener_supervised.bat treats it as "someone else is
# already serving": that supervisor stops instead of restarting a doomed process every 3 seconds for ever (two supervisors can briefly
# coexist at logon: the Startup shortcut and the listener guard task).
EXIT_PORT_IN_USE = 98

# This process is meant to run continuously in the background (started at
# Windows login, per the Startup-folder shortcut) -- so an edit to anki.py,
# pipeline.py, or any other module here would otherwise sit unused in the
# already-imported, already-running process until someone remembers to
# manually restart it. Instead, a background thread polls this package's
# .py files for a newer mtime than what was loaded at startup and, once no
# lesson is actively mid-pipeline, restarts the whole process so the next
# bookmarklet trigger picks up the change automatically.
PACKAGE_DIR = Path(__file__).resolve().parent
CODE_CHECK_INTERVAL_SECONDS = settings.get("listener.code_check_interval_seconds")

# The per-lesson audit (audit.py) only exists once a run has started. This file is the trail for everything
# before and around that: a bookmarklet press and what became of it (queued / duplicate / rejected), each worker
# run, a code-change restart, and every process start and exit. A start with no matching "process_exit" means the
# process was killed from outside; a "process_exit" with no start means it died before serving.
EVENTS_PATH = PACKAGE_DIR.parents[1] / "logs" / "listener_events.jsonl"
EVENTS_MAX_BYTES = 1_000_000   # past this the event log becomes listener_events.old.jsonl (one older generation is kept)
_events_lock = threading.Lock()


def _ev(kind: str, /, **data) -> None:
    """One JSON line in EVENTS_PATH. Never raises: logging must not be able to break the listener. `kind` is positional-only so that
    an event can carry a field of that name (a keyword `kind=` used to collide with it and crash the /correct endpoint)."""
    try:
        rec = {"at": datetime.now().isoformat(timespec="seconds"), "pid": os.getpid(), "event": kind, **data}
        with _events_lock:
            EVENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
            if EVENTS_PATH.exists() and EVENTS_PATH.stat().st_size > EVENTS_MAX_BYTES:
                EVENTS_PATH.replace(EVENTS_PATH.with_name(EVENTS_PATH.stem + ".old" + EVENTS_PATH.suffix))   # one older generation, like listener.log
            with open(EVENTS_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:  # noqa: BLE001 -- the event log never stops the listener, but the failure is said
        print(f"    note: listener event not recorded: {type(e).__name__}: {e}")


class _Stamped:
    """Wraps a text stream so every non-empty line starts with [MM-DD HH:MM:SS]. listener.log had no times at all."""

    def __init__(self, inner):
        self._inner = inner
        self._bol = True
        self._lock = threading.Lock()

    def write(self, s):
        if not s:
            return 0
        with self._lock:
            out = []
            for part in s.splitlines(True):
                if self._bol and part.strip():
                    out.append(datetime.now().strftime("[%m-%d %H:%M:%S] "))
                out.append(part)
                self._bol = part.endswith("\n")
            self._inner.write(redact("".join(out)))
        return len(s)

    def flush(self):
        self._inner.flush()

    def __getattr__(self, name):
        return getattr(self._inner, name)

_active_runs = 0          # lessons queued OR running: the code-reload watcher must not restart while > 0
_active_runs_lock = threading.Lock()

# Lessons are processed ONE AT A TIME, in the order they were triggered. Running two at once is
# unsafe: lessons read-modify-write the same cumulative rule cards in Anki (a concurrent update
# would be lost), lesson numbers/tags come from the archive order, and the model quota is shared.
# So every trigger is queued and a single worker thread drains the queue.
_jobs: "queue.Queue[tuple[str, str]]" = queue.Queue()
_pending: set[tuple[str, str]] = set()   # (course, lesson) already queued or running
_worker_started = False


def _job_key(url: str, course_id: str) -> tuple[str, str]:
    try:
        return course_id, extract_video_id(url)
    except Exception:  # an unparseable URL still gets processed (and fails visibly), keyed by itself
        return course_id, url


def enqueue_lesson(url: str, course_id: str) -> tuple[str, int]:
    """Queue a lesson. Returns ("duplicate", 0) if the same lesson is already queued or running
    (a double click must not process it twice), else ("queued", position) where position 1 means
    it starts right away and N means N-1 lessons are ahead of it."""
    global _active_runs, _worker_started
    key = _job_key(url, course_id)
    with _active_runs_lock:
        if key in _pending:
            return "duplicate", 0
        _pending.add(key)
        _active_runs += 1
        position = _active_runs
        if not _worker_started:
            _worker_started = True
            threading.Thread(target=_worker_loop, daemon=True, name="lesson-worker").start()
    _jobs.put((url, course_id))
    return "queued", position


def _worker_loop() -> None:
    """Single consumer of the lesson queue; never dies on a failing lesson."""
    global _active_runs
    while True:
        url, course_id = _jobs.get()
        try:
            print(f"\n{'=' * 60}")
            print(f"Triggered via bookmarklet: {url} [course={course_id}]")
            _ev("run_start", url=url, course=course_id)
            dashboard.start(url)
            print("=" * 60)
            incomplete_run = False
            try:
                result = process_lesson(url, course_id)
                ok, message = result.ok, result.message
                incomplete_run = bool(getattr(result, "incomplete", False))
            except Exception as e:  # process_lesson reports its own failures; this is the last resort
                traceback.print_exc()
                ok, message = False, f"Unexpected error: {e}"
            print(f"\n[{'OK' if ok else 'FAILED'}] {message}\n")
            _ev("run_end", url=url, course=course_id, ok=ok, message=str(message)[:300])
            dashboard.finished(ok, message)
            title = "Flashcard pipeline: FAILED" if not ok else ("Flashcard pipeline: done, INCOMPLETE" if incomplete_run else "Flashcard pipeline: done")
            send_toast(title, message, ok=ok, log=print)
        finally:
            dashboard.end()
            with _active_runs_lock:
                _active_runs -= 1
                _pending.discard(_job_key(url, course_id))
            _jobs.task_done()


RETRY_CHECK_INTERVAL_SECONDS = settings.get("listener.retry_check_interval_seconds")


def _retry_due_lessons(now: float | None = None, enqueue=None) -> int:
    """Replays, by itself, a lesson that finished with taught words still without a card (incomplete.py) once its pause is over.
    Only while the listener is idle, one lesson per call, and never while the Gemini quota is closed on every model: then waiting
    would not help, so the lesson is parked for the person (and a toast says so) instead of being asked again and again. The replay is
    the ordinary pipeline run for that lesson (its archived transcript and cached answers are reused, nothing is downloaded).
    Returns how many lessons were queued."""
    from . import archive, incomplete, models as _models
    enqueue = enqueue or enqueue_lesson
    with _active_runs_lock:
        if _active_runs > 0:
            return 0
    for marker in incomplete.due(now):
        course_id, video_id = marker["course"], marker["video_id"]
        try:
            course = get_course(course_id)
        except ValueError:
            incomplete.clear(course_id, video_id)    # a course that no longer exists has nothing to complete
            continue
        chain = get_chain(course.gemini_models, skip_cooling=False)
        if _models.seconds_until_open(chain) > 0:
            reason = "the Gemini quota is closed on every model -- run the lesson again when it reopens"
            incomplete.stop(course_id, video_id, reason)
            _ev("auto_retry_stopped", course=course_id, video=video_id, reason=reason)
            send_toast("Flashcard pipeline: lesson still incomplete", f"'{marker.get('title') or video_id}': {reason}.", ok=False, log=print)
            continue
        record = archive.get_lesson(course_id, video_id)
        url = record.url if record is not None and record.url else f"https://www.youtube.com/watch?v={video_id}"
        incomplete.note_retry(course_id, video_id, now)
        status, _position = enqueue(url, course_id)
        _ev("auto_retry", course=course_id, video=video_id, queued=status, attempt=int(marker.get("attempts", 0)) + 1)
        print(f"\nAutomatic retry of an incomplete lesson ({course_id}, {video_id}): {', '.join(marker.get('words') or []) or 'unchecked'}")
        return 1
    return 0


def _retry_failed_lessons(now: float | None = None, enqueue=None) -> int:
    """Runs again, by itself, a lesson that failed or was cut off (stays.py), as Life Compass does: 5, 10, 20, 40 minutes then hourly,
    up to retry.max_attempts counted attempts (a run that sent no request to Google is not counted; five times as many runs in all
    is the hard stop), and nothing is sent while the quota is closed on every model."""
    from . import incomplete, models as _models
    from . import runlock
    enqueue = enqueue or enqueue_lesson
    now = time.time() if now is None else now
    with _active_runs_lock:
        if _active_runs > 0:
            return 0
    if runlock.busy():                                      # a CLI run or a repair is working: not now
        return 0
    for course_id in stays.courses():
        try:
            course = get_course(course_id)
        except ValueError:
            continue
        for stay in stays.all_stays(course_id):
            video_id = stay["video_id"]
            if stay.get("gave_up") or (incomplete.load(course_id, video_id) or {}).get("state") == incomplete.PENDING:
                continue
            retries, tries = stay.get("retries", 0), stay.get("tries", 0)
            if retries >= settings.get("retry.max_attempts") or tries >= 5 * settings.get("retry.max_attempts"):
                stays.give_up(course_id, video_id)
                _ev("auto_retry_gave_up", course=course_id, video=video_id, attempts=retries)
                send_toast("Flashcard pipeline: lesson given up", f"{video_id}: {retries} automatic retries failed.", ok=False, log=print)
                continue
            if now - stay.get("last_run", 0) < stays.retry_delay(tries):
                continue
            if _models.seconds_until_open(get_chain(course.gemini_models, skip_cooling=False)) > 0:
                continue
            stays.note_retry(course_id, video_id, count=stay.get("sent") is not False)   # unknown (cut off) counts
            status, _position = enqueue(stay["url"], course_id)
            _ev("auto_retry", course=course_id, video=video_id, queued=status, attempt=retries + 1)
            print(f"\nAutomatic retry of a failed lesson ({course_id}, {video_id})")
            return 1
    return 0


def _warm_status() -> None:
    """Reads the slow parts of the status page (Task Scheduler, Anki) once at start, so the first visit does not wait for them."""
    try:
        dashboard.data(get_course(DEFAULT_COURSE_ID))
    except Exception as e:  # noqa: BLE001 - only a head start
        print(f"    note: status page warm-up failed: {e}")


def _retry_loop() -> None:
    while True:
        time.sleep(RETRY_CHECK_INTERVAL_SECONDS)
        try:
            _retry_due_lessons()
            _retry_failed_lessons()
        except Exception as e:  # noqa: BLE001 - a bookkeeping thread must never die
            print(f"  warning: the automatic-retry check failed: {e}")


def _code_signature() -> float:
    """Latest mtime across every .py file in this package (courses/
    included), used as a cheap "has anything changed on disk" fingerprint."""
    try:
        latest = settings.SETTINGS_PATH.stat().st_mtime  # a changed setting is picked up like changed code
    except OSError:
        latest = 0.0
    for path in PACKAGE_DIR.rglob("*.py"):
        try:
            latest = max(latest, path.stat().st_mtime)
        except OSError:
            continue
    return latest


def _code_problem() -> str | None:
    """Why the package would not start (the last line of the import error), or None when `import flashcards.listener` works in a fresh
    interpreter. A change that breaks the code must not be restarted into: the supervisor would only start the broken file again
    every few seconds with the bookmarklet dead the whole time (listener.log shows 15 crashes in a row from one half-saved file).
    A check that cannot run (timeout, no interpreter) says nothing, and the restart goes ahead as it always did."""
    try:
        proc = subprocess.run([sys.executable, "-B", "-c", "import flashcards.listener"], capture_output=True, text=True, timeout=90,
                              env={**os.environ, "PYTHONPATH": str(PACKAGE_DIR.parent)},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        return None
    lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
    return lines[-1] if lines else f"the import exited with code {proc.returncode}"


def _watch_for_code_changes(server: ThreadingHTTPServer) -> None:
    baseline = _code_signature()
    while True:
        time.sleep(CODE_CHECK_INTERVAL_SECONDS)
        current = _code_signature()
        if current <= baseline:
            continue

        with _active_runs_lock:
            busy = _active_runs > 0
        if busy:
            # A lesson is mid-pipeline right now -- don't kill it partway
            # through. `baseline` deliberately stays unchanged so this same
            # change keeps getting noticed on every poll until we're
            # actually idle, instead of needing a second file edit to
            # trigger the restart.
            continue

        problem = _code_problem()
        if problem:
            # The running listener still works: keep it. Only the NEXT save (the fix) is looked at again.
            print(f"\nCode change detected on disk, but it does not load ({problem}) -- keeping the running listener until it is fixed.")
            _ev("code_change_ignored", problem=problem)
            baseline = current
            continue

        print("\n" + "=" * 60)
        print("Code change detected on disk -- restarting to pick it up.")
        _ev("code_change_restart")
        print("=" * 60)
        server.shutdown()  # unblocks serve_forever() back in main()
        return


# Who may call the listener. It only ever serves this machine's own pages, so a request from any other website (a page the person
# merely visits) must not be able to queue a lesson, spend the model quota or mark a review done:
#   * Host must be a loopback name (a DNS-rebinding page reaches 127.0.0.1 under its own hostname);
#   * a request that carries an Origin must come from YouTube (the bookmarklet); /correct and /reviewed also accept "null", which is
#     what a review sheet opened from disk (file://) sends;
#   * a request with no Origin is fine only if the browser says it is not cross-site (typed in the address bar, a local tool).
YOUTUBE_ORIGINS = frozenset({"https://www.youtube.com", "https://youtube.com", "https://m.youtube.com"})
_LOOPBACK_HOST = re.compile(r"^(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.I)
MAX_BODY_BYTES = 256 * 1024


def check_request(path: str, headers) -> str | None:
    """None when the request may proceed, otherwise the reason it is refused."""
    host = (headers.get("Host") or "").strip()
    if not _LOOPBACK_HOST.match(host):
        return f"Host {host!r} is not a loopback name"
    origin = headers.get("Origin")
    allowed = YOUTUBE_ORIGINS if path == "/process" else YOUTUBE_ORIGINS | {"null"}
    if origin is not None:
        return None if origin in allowed else f"Origin {origin!r} may not call {path}"
    site = (headers.get("Sec-Fetch-Site") or "").lower()
    if site in ("", "none", "same-origin"):
        return None
    return f"cross-site request without an Origin (Sec-Fetch-Site: {site})"


class Handler(BaseHTTPRequestHandler):
    _allowed_origin: str | None = None

    def _gate(self, path: str) -> bool:
        """Applies check_request; refuses with 403 (and no CORS header) when it fails."""
        reason = check_request(path, self.headers)
        if reason:
            _ev("request_rejected", path=path, reason=reason)
            self._send(403, "forbidden", cors=False)
            return False
        self._allowed_origin = self.headers.get("Origin")
        return True

    def _send(self, status: int, body: str, content_type: str = "text/plain; charset=utf-8", cors: bool = True):
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        # The bookmarklet/review page run from other origins (youtube.com, or a file:// review sheet); without a CORS header the
        # browser blocks the fetch() response before JS ever sees it. Only the origin that passed _gate is echoed back.
        if cors and self._allowed_origin:
            self.send_header("Access-Control-Allow-Origin", self._allowed_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _send_json(self, status: int, obj: dict):
        self._send(status, json.dumps(obj, ensure_ascii=False), content_type="application/json; charset=utf-8")

    def do_OPTIONS(self):  # CORS preflight
        if not self._gate(urlparse(self.path).path):
            return
        self.send_response(204)
        if self._allowed_origin:
            self.send_header("Access-Control-Allow-Origin", self._allowed_origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Review-Token")
        self.end_headers()

    def _send_status_page(self, course_id: str) -> None:
        from . import status
        try:
            course = get_course(course_id)
        except Exception:
            self._send(404, f"unknown course {course_id!r}")
            return
        self._send(200, status.page(course), content_type="text/html; charset=utf-8")

    def do_GET(self):
        parsed = urlparse(self.path)
        if not self._gate(parsed.path):
            return
        if parsed.path == "/status":                       # a read-only page for the browser: where the course stands
            self._send_status_page((parse_qs(parsed.query).get("course") or [DEFAULT_COURSE_ID])[0])
            return
        if parsed.path == "/status/data":
            try:
                course = get_course((parse_qs(parsed.query).get("course") or [DEFAULT_COURSE_ID])[0])
            except ValueError:
                self._send(404, "unknown course")
                return
            self._send(200, json.dumps(dashboard.data(course), ensure_ascii=False), content_type="application/json; charset=utf-8")
            return
        if parsed.path == "/status/stream":                # live push (Server-Sent Events) for the status page
            try:
                course = get_course((parse_qs(parsed.query).get("course") or [DEFAULT_COURSE_ID])[0])
            except ValueError:
                self._send(404, "unknown course")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            from .monitor import stream_events

            def write(chunk: bytes) -> None:
                self.wfile.write(chunk)
                self.wfile.flush()

            try:
                stream_events(write, course)
            except OSError:                                 # the page was closed
                pass
            return
        if parsed.path != "/process":
            self._send(404, "not found")
            return

        qs = parse_qs(parsed.query)
        url = (qs.get("url") or [""])[0]
        course_id = (qs.get("course") or [DEFAULT_COURSE_ID])[0]
        if not url:
            _ev("press_rejected", reason="missing ?url=")
            self._send(400, "missing ?url=")
            return

        status, position = enqueue_lesson(url, course_id)
        _ev("press", url=url, course=course_id, result=status, position=position)
        if status == "duplicate":
            self._send(200, f"Already queued or running ({course_id}):\n{url}")
        elif position == 1:
            self._send(200, f"Started processing ({course_id}):\n{url}\n\nProgress is written to listener.log.")
        else:
            self._send(200, f"Queued ({course_id}): {position - 1} lesson(s) ahead of this one.\n{url}\n\nProgress is written to listener.log.")

    def _discard_body(self, length: int) -> None:
        """Reads and drops what an oversized request already sent, so that closing the connection does not reset it before the
        client gets the answer. Bounded in size and in waiting time; nothing is kept."""
        left = min(max(length, 0), 8 * MAX_BODY_BYTES)
        try:
            self.connection.settimeout(1)
            while left:
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass  # the client sent less than it announced: there is nothing more to read

    def do_POST(self):
        parsed = urlparse(self.path)
        # The body is read BEFORE any answer, refusals included: closing a connection that still holds unread bytes makes
        # Windows reset it, and the client then sees a dropped connection instead of the 403 or 404. An oversized body is
        # not read.
        length, raw, read_error = None, b"", None
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if 0 <= length <= MAX_BODY_BYTES:
                raw = self.rfile.read(length)
        except (ValueError, OSError) as e:
            read_error = e

        if not self._gate(parsed.path):
            return
        if parsed.path not in ("/correct", "/reviewed"):
            self._send(404, "not found")
            return
        if self.headers.get("Origin") == "null" and not secrets.compare_digest(
                (self.headers.get("X-Review-Token") or "").encode("utf-8"),
                review_token.token(review_state.DEFAULT_ROOT).encode("utf-8")):
            _ev("request_rejected", path=parsed.path, reason="Origin null without the review token")
            self._send_json(403, {"error": "rebuild this review sheet: python -m flashcards.cli review <cycle>"})
            return
        if read_error is None and not 0 <= length <= MAX_BODY_BYTES:
            self._discard_body(length)
            self._send_json(413, {"error": f"body must be at most {MAX_BODY_BYTES} bytes"})
            return

        try:
            if read_error is not None:
                raise read_error
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception as e:
            self._send_json(400, {"error": f"bad request body: {e}"})
            return

        course_id = body.get("course_id") or DEFAULT_COURSE_ID

        if parsed.path == "/reviewed":
            # The review page's "I finished the review" button: stops the review-day reminders for that cycle
            # (review_state.py).
            try:
                cycle_no = int(body.get("cycle_no"))
            except (TypeError, ValueError):
                self._send_json(400, {"error": "cycle_no must be an integer"})
                return
            review_state.mark_reviewed(review_state.DEFAULT_ROOT, course_id, cycle_no, datetime.now())
            _ev("reviewed", course=course_id, cycle_no=cycle_no)
            self._send_json(200, {"ok": True})
            return

        text = (body.get("text") or "").strip()
        words = body.get("words") or []
        pattern = body.get("pattern")

        if not text:
            self._send_json(400, {"error": "empty text"})
            return

        _ev("correct_request", course=course_id, kind="pattern" if isinstance(pattern, dict) else "writing", chars=len(text))
        try:
            course = get_course(course_id)
            if isinstance(pattern, dict):
                # Grammar-pattern practice (review page section 3): did the sentence use the pattern?
                pr = correct_pattern_writing(course, pattern, text, log=print)
                self._send_json(200, {
                    "corrected_text": pr.corrected_text,
                    "followed_pattern": pr.followed_pattern,
                    "feedback": pr.feedback,
                })
                return
            result = correct_writing(course, words, text, log=print)
            self._send_json(200, {
                "corrected_text": result.corrected_text,
                "used_words": result.used_words,
                "missing_words": result.missing_words,
                "feedback": result.feedback,
            })
        except Exception as e:
            print(f"    \u26a0 /correct failed: {e}")
            _ev("correct_failed", error=str(e)[:200])
            self._send_json(500, {"error": str(e)})

    def log_message(self, format, *args):
        pass  # suppress default per-request access log noise


def main():
    sys.stdout = _Stamped(sys.stdout)
    sys.stderr = _Stamped(sys.stderr)
    replaced = load_env()
    atexit.register(_ev, "process_exit")
    print("Gemini keys loaded: " + describe_keys())
    print("Gemini model chain: " + ", ".join(get_chain(skip_cooling=False)))
    if replaced:
        print("  (.env replaced inherited OS variable(s): " + ", ".join(replaced) + ")")
    try:
        server = ThreadingHTTPServer((LISTENER_HOST, PORT), Handler)
    except OSError as e:
        if getattr(e, "errno", None) in (errno.EADDRINUSE, 10048):   # 10048 = WSAEADDRINUSE
            print(f"Port {PORT} is already in use -- another listener is serving; this one exits ({EXIT_PORT_IN_USE}).")
            _ev("port_in_use", port=PORT)
            sys.exit(EXIT_PORT_IN_USE)
        raise
    print(f"Listening on http://127.0.0.1:{PORT} — click the bookmarklet on a finished lesson.")
    print("Progress is written to listener.log. Ctrl+C stops it when it runs in a console.")
    _ev("listener_started", port=PORT, keys=describe_keys(), models=get_chain(skip_cooling=False))

    threading.Thread(target=_warm_status, daemon=True, name="status-warm").start()

    watcher = threading.Thread(target=_watch_for_code_changes, args=(server,), daemon=True)
    watcher.start()
    threading.Thread(target=_retry_loop, daemon=True, name="incomplete-retry").start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
        _ev("listener_stopped")
        server.server_close()
        return

    # We only get here because _watch_for_code_changes() called
    # server.shutdown() after detecting an on-disk change. Just exit --
    # run_listener_supervised.bat (the actual launcher now; see
    # start_listener_silent.vbs) restarts this process the moment it sees
    # it exit, for ANY reason, which is also what recovers from a hard
    # startup crash (e.g. a syntax error mid-edit) that this in-process
    # watcher thread could never detect on its own since the crash would
    # happen before the watcher even starts. Relaunching directly from
    # here too (as this used to do, via subprocess.Popen) would race the
    # supervisor's own relaunch and fight over the same port.
    server.server_close()
    print("Exiting so the supervisor can relaunch with the updated code.")


if __name__ == "__main__":
    main()
