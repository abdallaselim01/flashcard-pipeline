"""The data behind the /status page, in the same shape as the Life Compass status page (the page is a port of that one).
Read only: run logs, their audit events, incomplete markers, the cool-down file, the archive. Never raises for one broken part."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import archive, dashboard, incomplete, models

LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"
STEPS = [("transcribe", "Transcribe"), ("extract", "Extract"), ("review", "Review"), ("rules", "Rules"),
         ("anki", "Anki"), ("sync", "Sync")]
KINDS = {"ok": "Succeeded", "partial": "Finished incomplete (will retry)", "busy": "Google busy (503)", "thinking": "Over-thinking (MAX_TOKENS)",
         "net": "Network or timeout", "quota": "Quota", "other": "Other", "running": "Running now"}
ATTEMPT_SHOW, RUNS_SCANNED, REPEAT_ACTION_COUNT = 30, 200, 5
_RUN_CACHE: dict = {}


def classify(text: str) -> tuple[str, str]:
    """(attempt kind, plain Arabic) of one error text."""
    low = (text or "").lower()
    if "429" in low or "resource_exhausted" in low or "quota" in low:
        return "quota", "Google quota is used up for this model on this key (429)."
    if "503" in low or "unavailable" in low or "high demand" in low:
        return "busy", "Google is busy (503): load on their side, not a fault here."
    if "max_tokens" in low or "output limit" in low:
        return "cut", "The answer was cut off at the token limit."
    if "timed out" in low or "timeout" in low or "deadline" in low:
        return "timeout", "The request exceeded the time limit and was stopped."
    if any(w in low for w in ("getaddrinfo", "connect", "network", "winerror", "ssl")):
        return "net", "Network connection problem."
    if "anki" in low:
        return "other", "Anki did not answer."
    return "other", "Another reason (original text below)."


_RUN_KIND = {"cut": "thinking", "timeout": "net", "busy": "busy", "quota": "quota", "net": "net", "other": "other"}
_WARNINGS = (
    (r"FALLBACK model (\S+?),", "attention", "Extraction used a fallback model ({0}), which is weaker at catching words.", False),
    (r"Recall check \(AI\): (\d+) taught", "handled", "The completeness check found {words} without a card and tried to add them.", False),
    (r"Completion pass errored", "attention", "The missing-words completion step failed.", True),
    (r"Recall check errored", "attention", "The completeness check failed.", True),
    (r"Formatting FAILED (\S+)", "attention", "The formatting check failed on item {0}.", True),
    (r"used up the output limit at (\w+)", "handled", "The answer was cut off at the token limit ({0}) and the request was sent again.", False),
    (r"Could not save story card", "attention", "The story card was not saved.", True),
    (r"Could not push rule updates", "attention", "The rule cards were not updated.", True),
    (r"Sync did not complete", "attention", "Sync did not finish. The cards are saved on this computer.", False),
    (r"Lesson incomplete", "attention", "Some words of the lesson have no card.", True),
    (r"TTS collision|Could not store audio", "attention", "A card has an audio problem.", True),
    (r"Could not (back up|refresh the lesson tags|generate cycle review)", "attention", "A side step did not complete.", True),
)


def _words(n: int) -> str:
    return "1 word" if n == 1 else f"{n} words"


def explain_warning(line: str) -> dict:
    for rx, level, ar, show_raw in _WARNINGS:
        m = re.search(rx, line)
        if m:
            words = _words(int(m[1])) if "{words}" in ar else ""
            return {"ar": ar.format(*m.groups(), words=words), "level": level, "raw": line[:300], "show_raw": show_raw}
    return {"ar": "Warning from the log (original text below).", "level": "attention", "raw": line[:300], "show_raw": True}


def _video_of(url: str) -> str:
    m = re.search(r"(?:replay:|[?&]v=|youtu\.be/|/shorts/|/live/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else (url or "")


def _run_info(path: Path) -> dict | None:
    """One run: its video, outcome, attempts (from the audit events plus the transcription lines of the text log) and warnings."""
    events = path.with_name(path.stem + "_audit") / "events.jsonl"
    try:
        st = path.stat()
        sig = (st.st_mtime, st.st_size, events.stat().st_size if events.exists() else 0)
        hit = _RUN_CACHE.get(str(path))
        if hit and hit[0] == sig:
            return hit[1]
        text = path.read_text(encoding="utf-8", errors="replace")
        rows = events.read_text(encoding="utf-8", errors="replace").splitlines() if events.exists() else []
        start = datetime.strptime(path.stem[:15], "%Y%m%d_%H%M%S").timestamp()
    except (OSError, ValueError):
        return None
    url = (re.search(r"^course=\S+ url=(\S+)", text, re.M) or [None, ""])[1]
    course = (re.search(r"^course=(\S+)", text, re.M) or [None, ""])[1]
    attempts, errors = [], []

    def add(offset, kind, ar):
        attempts.append({"at": datetime.fromtimestamp(start + offset).isoformat(timespec="seconds"), "kind": kind, "ar": ar})

    for line in rows:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        ev, t = e.get("event"), float(e.get("t") or 0)
        who = f"{e.get('stage') or ''} · {e.get('model') or ''}"
        if ev == "attempt_end" and e.get("ok"):
            add(t, "ok", "Succeeded · " + who)
        elif ev == "attempt_end":
            kind, ar = classify(str(e.get("error")))
            add(t, kind, f"{ar} · {who}")
            errors.append(str(e.get("error")))
        elif ev == "output_limit_retry":
            add(t, "cut", f"The answer was cut off at the token limit · {e.get('model')} · {e.get('level')}")
        elif ev == "transcription_checked":
            add(t, "ok", f"Transcription succeeded · {e.get('model')}")
    for m in re.finditer(r"^\[\+\s*([\d.]+)s\]\s+✗ (\S+) failed after [\d.]+s: (.*)$", text, re.M):
        kind, ar = classify(m[3])
        add(float(m[1]), kind, f"{ar} · Transcription · {m[2]}")
        errors.append(m[3])
    attempts.sort(key=lambda a: a["at"])
    fin = re.search(r"^=== run finished: (.*?) \(total ([\d.]+)s\) ===", text, re.M)
    warnings = [m.strip() for m in re.findall(r"^\[\+\s*[\d.]+s\]\s+(⚠.*)$", text, re.M)]
    failed_formatting = re.search(r"Formatting FAILED \S+?(?= |\.|$)", text)
    if failed_formatting:
        warnings.append(failed_formatting[0])
    if not fin:
        kind = "other"
    elif fin[1].startswith("ok"):
        kind = "partial" if "Lesson incomplete" in text else "ok"
    else:
        kind = _RUN_KIND[classify(errors[-1] if errors else fin[1])[0]]
    info = {"video": _video_of(url), "course": course, "start": start, "mtime": st.st_mtime, "finished": bool(fin),
            "outcome": fin[1] if fin else "", "seconds": float(fin[2]) if fin else None, "kind": kind,
            "attempts": attempts, "warnings": warnings[:6], "last_error": errors[-1] if errors else ""}
    _RUN_CACHE[str(path)] = (sig, info)
    return info


def _runs(course_id: str) -> list:
    """Every run of the course, oldest first."""
    paths = sorted((LOGS_DIR / course_id).glob("2*.log"))[-RUNS_SCANNED:]
    return [i for i in map(_run_info, paths) if i]


def _history(video: str, runs: list, live: bool) -> dict:
    mine = [r for r in runs if r["video"] == video]
    out_runs, every, counts, prev_end = [], [], {}, None
    for n, r in enumerate(mine):
        if prev_end is not None and r["start"] - prev_end > 900:
            gap = {"kind": "gap", "minutes": int((r["start"] - prev_end) // 60),
                   "at": datetime.fromtimestamp(prev_end).isoformat(timespec="seconds")}
            out_runs.append(gap)
            every.append(gap)
        running = live and n == len(mine) - 1 and not r["finished"]
        kind = "running" if running else r["kind"]
        out_runs.append({"kind": kind, "ar": KINDS[kind], "seconds": r["seconds"]})
        counts[kind] = counts.get(kind, 0) + 1
        attempts = [dict(a) for a in r["attempts"]]
        if attempts:
            attempts[0]["run_start"] = True
        every += attempts
        prev_end = r["start"] + (r["seconds"] or 0)
    call = dashboard.CALL
    if live and call:
        every.append({"at": datetime.fromtimestamp(call["since"]).isoformat(timespec="seconds"), "kind": "running",
                      "ar": "Request sent, no answer yet"})
    real = [a for a in every if a["kind"] != "gap"]
    attempt_counts: dict = {}
    for a in real:
        attempt_counts[a["kind"]] = attempt_counts.get(a["kind"], 0) + 1
    shown, left = [], ATTEMPT_SHOW
    for a in reversed(every):
        if a["kind"] != "gap":
            if not left:
                break
            left -= 1
        shown.append(a)
    return {"runs": out_runs, "counts": counts, "attempts": shown[::-1], "attempt_counts": attempt_counts,
            "attempts_total": len(real), "last_run_seconds": int(time.time() - mine[-1]["start"]) if mine else None,
            "last_run_ar": out_runs[-1]["ar"] if mine else None}


def _repeat(history: dict) -> dict | None:
    n, kind = 0, None
    for r in reversed(history["runs"]):
        k = r["kind"]
        if k in ("gap", "running"):
            continue
        if k in ("ok", "partial") or (kind and k != kind):
            break
        kind, n = k, n + 1
    needs = kind == "other"
    return {"kind": kind, "ar": KINDS[kind], "count": n, "needs_you": needs,
            "tail": "See the technical details on the lesson card." if needs else "The system is handling it by itself."} if n else None


def _steps(current: int | None) -> list:
    return [{"key": k, "ar": ar, "state": "todo" if current is None else
             "done" if i < current else "current" if i == current else "todo"} for i, (k, ar) in enumerate(STEPS)]


def _title(course_id: str, video: str) -> str:
    rec = archive.get_lesson(course_id, video)
    return rec.title if rec else video


def _videos(course_id: str, runs: list, longest) -> list:
    now, out = time.time(), []
    if dashboard.CURRENT:
        url, call = dashboard.CURRENT["url"], dict(dashboard.CALL)
        video = _video_of(url)
        history = _history(video, runs, True)
        last = runs[-1] if runs and runs[-1]["video"] == video and not runs[-1]["finished"] else None
        out.append({"video_id": video, "title": _title(course_id, video), "url": url, "stage": "", "state": "running",
                    "attempts": 0, "truth": "recorded", "since_start_seconds": now - dashboard.CURRENT["since"],
                    "live_log_seconds": int(now - last["mtime"]) if last else None,
                    "waiting_for_model": bool(call), "waiting_seconds": int(now - call["since"]) if call else None,
                    "wait_model": f"{call['model']} · thinking {call['level']}" if call else None,
                    "wait_key": ("fallback key" if call["key"] else "primary key") if call else None,
                    "wait_limit_seconds": int(models.REQUEST_TIMEOUT_MS / 1000), "wait_longest_seconds": longest,
                    "reason": {"kind": "running", "ar": "Running now.", "raw": ""}, "next_ar": "", "next_seconds": None,
                    "history": history, "repeat": _repeat(history), "steps": _steps(dashboard._current_step())})
    for m in incomplete.all_markers(course_id):
        if m.get("state") != incomplete.PENDING or (out and out[0]["video_id"] == m["video_id"]):
            continue
        history = _history(m["video_id"], runs, False)
        left = max(0, int((m.get("next_try") or now) - now))
        total = incomplete.RETRY_DELAYS_MINUTES[min(int(m.get("attempts", 0)), len(incomplete.RETRY_DELAYS_MINUTES) - 1)] * 60
        words = ", ".join(m.get("words") or [])
        out.append({"video_id": m["video_id"], "title": m.get("title") or m["video_id"], "url": "", "stage": "",
                    "state": "waiting", "attempts": m.get("attempts", 0), "truth": "recorded",
                    "since_start_seconds": now - m.get("last_run", now), "waiting_for_model": False,
                    "reason": {"kind": "other", "raw": "", "ar": f"The lesson finished incomplete: {words}" if words else "The lesson finished incomplete and the word check did not run."},
                    "next_ar": "Will retry automatically", "next_seconds": left, "next_total_seconds": total,
                    "history": history, "repeat": _repeat(history), "steps": _steps(2)})
    return out


def _daily_budget() -> int:
    """Requests per key per day: read from the config.toml of the project that owns the shared keys, 20 without one."""
    import tomllib
    from .config import PROJECT_ROOT

    source = os.environ.get("GEMINI_KEYS_FILE", "").strip()
    try:
        text = ((PROJECT_ROOT / source).parent / "config.toml").read_text(encoding="utf-8-sig") if source else ""
        return int(tomllib.loads(text)["quota"]["daily_request_budget"])
    except (OSError, ValueError, KeyError, TypeError):
        return 20


def _other_project(reset: float) -> tuple[dict, dict, bool]:
    """What the project that owns the shared keys file (GEMINI_KEYS_FILE) used and closed today, as {(key id, model): value},
    read from its two state files. Display only. Empty without a shared file; the third value is True when a shared file is
    set but its records cannot be read, so the page says the totals are short instead of showing them as the whole."""
    from datetime import timezone
    from dotenv import dotenv_values
    from .config import PROJECT_ROOT

    source = os.environ.get("GEMINI_KEYS_FILE", "").strip()
    if not source:
        return {}, {}, False
    env_file = PROJECT_ROOT / source
    values = dotenv_values(env_file)
    unread = [] if env_file.is_file() and (env_file.parent / "data").is_dir() else [source]
    tags = {"GEMINI_API_KEY": "", "GEMINI_API_KEY_BACKUP": "backup:", **{f"GEMINI_API_KEY_{n}": f"key{n}:" for n in range(3, 21)}}

    def read(name):
        try:
            return json.loads((env_file.parent / "data" / name).read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}   # nothing written yet
        except (OSError, ValueError):
            unread.append(name)
            return {}

    usage, flags = read("gemini_usage_state.json"), read("gemini_exhausted_state.json").get("until", {})
    day = datetime.fromtimestamp(reset - 43200, timezone.utc).date().isoformat()
    counts = usage.get("counts", {}) if usage.get("day") == day else {}
    used, closed = {}, {}
    for name, tag in tags.items():
        kid = models._key_id((values.get(name) or "").strip())
        if not kid:
            continue
        for table, out in ((counts, used), (flags, closed)):
            for state_key, value in table.items():
                model = state_key[len(tag):]
                if state_key.startswith(tag) and ":" not in model:
                    out[(kid, model)] = value
    return used, closed, bool(unread)


def _quota(course, hist: dict) -> dict:
    now, chain = time.time(), models.get_chain(course.gemini_models, skip_cooling=False)
    cooldowns, today = models._read_cooldowns(), {}
    for row in _status_rows():
        if row.get("kind") not in ("run", "net") and row.get("t", 0) >= hist["reset"] - 86400:
            slot = (row.get("kid"), row.get("model"))
            today[slot] = today.get(slot, 0) + 1
    budget = _daily_budget()
    other_used, other_closed, partial = _other_project(hist["reset"])
    keys = []
    for i, key in enumerate(models._keys()):
        kid = models._key_id(key)
        per_model = {m: today.get((kid, m), 0) + int(other_used.get((kid, m), 0)) for m in chain}
        until = [max(cooldowns.get(f"{m}|{kid}", 0), float(other_closed.get((kid, m), 0))) for m in chain]
        shut = bool(until) and min(until) > now
        used = sum(per_model.values())
        keys.append({"label": f"Key {i + 1}", "used": used, "budget": budget, "models": per_model,
                     "full": shut or used >= budget,
                     "flagged_until": datetime.fromtimestamp(min(until)).isoformat(timespec="minutes") if shut else None})
    if os.environ.get("GEMINI_KEYS_FILE"):   # keys are used last-first; show them in the shared file's order
        keys.reverse()
        for n, k in enumerate(keys, 1):
            k["label"] = f"Key {n}"
    held = [k["flagged_until"] for k in keys if k["flagged_until"]]
    return {"keys": keys, "used": sum(k["used"] for k in keys), "budget": budget * len(keys), "models": chain,
            "shared": bool(os.environ.get("GEMINI_KEYS_FILE")), "partial": partial,
            "blocked_until": min(held) if keys and len(held) == len(keys) else None,
            "reset_in_seconds": int(hist["reset"] - now),
            "reset_at": datetime.fromtimestamp(hist["reset"]).isoformat(timespec="minutes")}


def _status_rows() -> list:
    try:
        lines = dashboard.LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def overall(a: dict) -> dict:
    videos, quota = a["videos"], a["quota"] or {}
    if a["health"]:
        return {"level": "action", "ar": "Needs your attention: " + a["health"][0]}
    if a["abandoned"]:
        return {"level": "action", "ar": f"Needs your attention: automatic retry stopped on {len(a['abandoned'])} lesson(s)."}
    for v in videos:
        rp = v["repeat"] or {}
        if rp.get("count", 0) >= REPEAT_ACTION_COUNT:
            return {"level": "action" if rp["needs_you"] else "attention",
                    "ar": f"Same failure {rp['count']} times in a row: {rp['ar']} {rp['tail']}"}
    running = [v for v in videos if v["state"] == "running"]
    if running:
        v = running[0]
        if v["waiting_for_model"] and v["wait_longest_seconds"] and v["waiting_seconds"] > v["wait_longest_seconds"]:
            return {"level": "attention", "ar": "Waiting for Google longer than ever before."}
        step = next((s["ar"] for s in v["steps"] if s["state"] == "current"), "")
        return {"level": "running", "ar": "Working on a lesson now" + (f": {step}" if step else "")}
    if quota.get("blocked_until"):
        return {"level": "attention", "ar": "Quota is closed on every key."}
    if videos:
        return {"level": "attention", "ar": "An incomplete lesson is waiting for the automatic retry."}
    return {"level": "ok", "ar": "All good, no lesson running."}


def collect(course) -> dict:
    now = time.time()
    a: dict = {"now": datetime.now().isoformat(timespec="seconds"), "videos": [], "recent": [], "quota": None, "health": [],
               "tasks": [], "abandoned": [], "lessons": None, "background": None, "repeat_threshold": REPEAT_ACTION_COUNT,
               "listener": {"pid": os.getpid(), "since_seconds": int(now - dashboard.STARTED)}, "errors": []}

    def part(name, fn):
        try:
            a[name] = fn()
        except Exception as e:  # noqa: BLE001 - one broken part must not take the page down
            a["errors"].append(f"{name}: {type(e).__name__}: {e}")

    hist, runs = dashboard._history(), []
    try:
        runs = _runs(course.id)
    except Exception as e:  # noqa: BLE001
        a["errors"].append(f"logs: {e}")
    part("quota", lambda: _quota(course, hist))
    part("videos", lambda: _videos(course.id, runs, hist["longest"]))
    part("lessons", lambda: dashboard._cached("lessons:" + course.id, 30, lambda: dashboard._lessons(course)))

    def tasks():
        rows = dashboard._cached("tasks", 60, dashboard._tasks)
        if rows is None:
            raise OSError("Could not read the scheduled tasks")
        state = {"failed": "stale", "missing": "stale", "off": "stale"}
        return [{"key": r["name"], "ar": r["name"], "state": state.get(r["state"], r["state"]), "why": r["state"],
                 "age_seconds": now - datetime.fromisoformat(r["last"]).timestamp() if r["last"] else None} for r in rows]

    part("tasks", tasks)
    part("health", lambda: [f"Task “{t['ar']}” " + {"failed": "failed", "missing": "is not registered", "off": "is disabled"}[t["why"]]
                            for t in a["tasks"] if t["state"] == "stale"])
    part("abandoned", lambda: [
        {"video_id": m["video_id"], "title": m.get("title"), "kind": m["state"], "attempts": m.get("attempts", 0),
         "note": m.get("reason", ""), "age_seconds": now - m.get("last_run", now),
         "reason": {"ar": ", ".join(m.get("words") or [])}}
        for m in incomplete.all_markers(course.id) if m.get("state") != incomplete.PENDING])

    def recent():
        out = []
        for r in ((a["lessons"] or {}).get("recent") or []):
            vid = r["video_id"]
            last = next((x for x in reversed(runs) if x["video"] == vid and x["finished"]), None)
            out.append({"title": f"#{r['no']} {r['title']}", "cards": r["cards"], "ok": True, "at": r["when"],
                        "warnings_info": [explain_warning(w) for w in (last or {}).get("warnings", [])]})
        return out

    part("recent", recent)
    a["overall"] = overall(a)
    return a


def change_signature(course_id: str) -> tuple:
    files = [dashboard.LOG, models.COOLDOWN_FILE] + sorted((LOGS_DIR / course_id).glob("2*.log"))[-3:]
    files += sorted(incomplete.INCOMPLETE_DIR.glob("*/*.json"))
    sig = [dashboard.CURRENT.get("url"), dashboard.CURRENT.get("last"), dashboard.CALL.get("since")]
    for p in files:
        try:
            s = p.stat()
            sig.append((str(p), s.st_mtime_ns, s.st_size))
        except OSError:
            continue
    return tuple(sig)


def stream_events(write, course, interval: float = 0.5, push_every: float = 5.0, stop=lambda: False) -> None:
    """Server-Sent Events: the whole answer at once, again the moment something changes, and at least every push_every s."""
    last_sig, sent = None, 0.0
    while not stop():
        sig, now = change_signature(course.id), time.time()
        if sig != last_sig or now - sent >= push_every:
            write(("data: " + json.dumps(collect(course), ensure_ascii=False) + "\n\n").encode("utf-8"))
            last_sig, sent = sig, now
        time.sleep(interval)
