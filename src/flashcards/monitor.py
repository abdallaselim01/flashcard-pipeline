"""The data behind the /status page, in the same shape as the Life Compass status page (the page is a port of that one).
Read only: run logs, their audit events, incomplete markers, the cool-down file, the archive. Never raises for one broken part."""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import archive, dashboard, health, incomplete, models, runlock, stays

LOGS_DIR = Path(__file__).resolve().parents[2] / "logs"
STEPS = [("transcribe", "Transcribe"), ("extract", "Extract"), ("review", "Review"), ("rules", "Rules"),
         ("anki", "Anki"), ("sync", "Sync")]
KINDS = {"ok": "Succeeded", "partial": "Finished incomplete (will retry)", "busy": "Google busy (503)", "thinking": "Over-thinking (MAX_TOKENS)",
         "net": "Network or timeout", "youtube": "YouTube sign-in", "quota": "Quota", "other": "Other", "running": "Running now",
         "stopped": "Stopped before finishing"}
ATTEMPT_SHOW, RUNS_SCANNED, REPEAT_ACTION_COUNT = 30, 200, 5
HISTORY_RUNS, LIVE_LOG_WINDOW_SECONDS, ABANDONED_SHOW_SECONDS = 60, 30 * 60, 14 * 24 * 3600
_REPEAT_TAIL = {
    "busy": "The fault is on Google's side; nothing is needed from you: the system retries by itself.",
    "thinking": "The reply is cut at the token limit and the system retries by itself; nothing is needed from you.",
    "net": "A network drop or timeout; all that is needed is a working connection.",
    "youtube": "YouTube asks for a sign-in: see the failure reason on the lesson card.",
    "quota": "The quota is used up: the lesson waits for the reset; nothing is needed from you.",
    "other": "The rules do not recognise the cause: see the technical details on the lesson card.",
}
_RUN_CACHE: dict = {}


def classify(text: str) -> tuple[str, str]:
    """(attempt kind, plain Arabic) of one error text."""
    low = (text or "").lower()
    if "for the authentication" in low or "sign in to confirm" in low or "not a bot" in low or "--cookies" in low:
        return "youtube", "YouTube asked for a sign-in (cookies) before giving the audio; nothing reached Google."
    if "503" in low or "unavailable" in low or "high demand" in low:
        return "busy", "Google is busy (503): load on their side, not a fault here."
    if "429" in low or "resource_exhausted" in low or "quota" in low:
        return "quota", "Google quota is used up for this model on this key (429)."
    if any(w in low for w in ("max_tokens", "output limit", "finish_reason", "empty response", "no text")):
        return "cut", "The answer was cut off at the token limit or came back empty."
    if "timed out" in low or "timeout" in low or "deadline" in low:
        return "timeout", "The request exceeded the time limit and was stopped."
    if any(w in low for w in ("getaddrinfo", "connecterror", "connection", "network", "winerror", "ssl", "name resolution")):
        return "net", "Network connection problem."
    if "anki" in low:
        return "other", "Anki did not answer."
    return "other", "Another reason (original text below)."


_RUN_KIND = {"cut": "thinking", "timeout": "net", "busy": "busy", "quota": "quota", "net": "net", "youtube": "youtube", "other": "other"}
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


def explain(error: str) -> dict:
    """The full sentence for a queue card, with the same detail as the life-compass explain_error."""
    kind, ar = classify(error)
    low = error.lower()
    if kind == "busy":
        ar = "Google is busy (503): the model is under load on their side, not a fault here. It retries by itself."
    elif kind == "quota":
        ar = "The daily Google quota is used up. It continues by itself after the reset."
    elif kind == "net":
        ar = "Network connection problem. It does not count as an attempt and retries by itself."
    elif kind == "timeout":
        ar = "The request exceeded the time limit and was stopped. It will retry."
    elif kind == "cut":
        reason = re.search(r"finish_reason=([A-Za-z_]+)", error)
        thought = re.search(r"thoughts_token_count=(\d+)", error)
        if reason and reason[1].upper() not in ("MAX_TOKENS", "STOP"):
            ar = f"Google stopped the reply before it finished ({reason[1].upper()}). The partial reply is not stored; it will retry."
        elif "max_tokens" in low or thought:
            used = f" ({int(thought[1]):,} tokens)" if thought else ""
            ar = f"The model kept thinking{used} until the output limit ran out. The attempt used quota; it will retry."
        else:
            ar = "The model returned an empty reply. The attempt used quota; it will retry."
    return {"kind": {"cut": "model_empty", "busy": "google_busy", "net": "network"}.get(kind, kind), "ar": ar, "raw": error[:300]}


def _background(now: float, videos: list) -> dict | None:
    """Work that no queue card explains: a health check, repair or library update holding the run lock."""
    if any(v["state"] == "running" for v in videos):
        return None
    owner = runlock.busy()
    if not owner:
        return None
    name, _, rest = owner.partition(" (")
    since = re.search(r"since (\d\d:\d\d:\d\d)", rest)
    seconds = 0
    if since:
        start = datetime.combine(datetime.now().date(), datetime.strptime(since[1], "%H:%M:%S").time()).timestamp()
        seconds = int(max(0, now - start))
    return {"label": name, "seconds": seconds}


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
    if not fin:  # stopped midway: judge it by its last request, a success is not a fault
        last = attempts[-1]["kind"] if attempts else ""
        kind = "stopped" if last == "ok" else _RUN_KIND.get(last, "other")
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


def _history(video: str, runs: list, live: bool, since_ts: float | None = None) -> dict:
    """The runs of one video since it entered the pipeline this time (`since_ts`), as on the life-compass page."""
    mine = [r for r in runs if r["video"] == video and (since_ts is None or r["start"] >= since_ts - 300)][-HISTORY_RUNS:]
    out_runs, every, counts, prev_end = [], [], {}, None
    for n, r in enumerate(mine):
        if prev_end is not None and r["start"] - prev_end > 900:
            gap = {"kind": "gap", "minutes": int((r["start"] - prev_end) // 60),
                   "at": datetime.fromtimestamp(prev_end).isoformat(timespec="seconds")}
            out_runs.append(gap)
            every.append(gap)
        running = not r["finished"] and ((live and n == len(mine) - 1) or time.time() - r["mtime"] < LIVE_LOG_WINDOW_SECONDS)
        kind = "running" if running else r["kind"]
        out_runs.append({"kind": kind, "ar": KINDS[kind], "seconds": r["seconds"]})
        counts[kind] = counts.get(kind, 0) + 1
        attempts = [dict(a) for a in r["attempts"]]
        if not attempts and r["finished"] and kind not in ("ok", "partial"):
            attempts = [{"at": datetime.fromtimestamp(r["start"]).isoformat(timespec="seconds"), "kind": "none",
                         "ar": "The run stopped before sending any request to the model"}]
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
        if k in ("ok", "partial", "stopped") or (kind and k != kind):
            break
        kind, n = k, n + 1
    needs = kind in ("youtube", "other")
    return {"kind": kind, "ar": KINDS[kind], "count": n, "needs_you": needs,
            "tail": _REPEAT_TAIL.get(kind, _REPEAT_TAIL["other"])} if n else None


def _steps(current: int | None) -> list:
    return [{"key": k, "ar": ar, "state": "todo" if current is None else
             "done" if i < current else "current" if i == current else "todo"} for i, (k, ar) in enumerate(STEPS)]


def _title(course_id: str, video: str) -> str:
    rec = archive.get_lesson(course_id, video)
    return rec.title if rec else video


def _longest_seen(step) -> float | None:
    """The slowest request of this stage that ever succeeded, as on the life-compass page; None when none is recorded."""
    if step is None:
        return None
    return max((r["sec"] for r in _status_rows() if r.get("kind") == "ok" and r.get("step") == step), default=None)


def _next(left: int, blocked_until: str | None) -> tuple[str, int | None]:
    """(sentence, countdown) of the next retry, worded as on the life-compass page."""
    until = datetime.fromisoformat(blocked_until).timestamp() if blocked_until else 0
    if until > time.time():
        return "Continues after the quota reset at " + datetime.fromtimestamp(until).strftime("%H:%M"), None
    if left <= 0:
        return "Next attempt in under two minutes", None
    return f"Next attempt in about {left} seconds", left


def _videos(course_id: str, runs: list, blocked_until: str | None = None) -> list:
    now, out = time.time(), []
    if dashboard.CURRENT:
        url, call = dashboard.CURRENT["url"], dict(dashboard.CALL)
        video = _video_of(url)
        marker = incomplete.load(course_id, video) or {}
        if marker.get("state") != incomplete.PENDING:
            marker = {}
        stay = stays.load(course_id, video) or {}
        since = stay.get("since") or marker.get("since") or marker.get("last_run") or dashboard.CURRENT["since"]
        history = _history(video, runs, True, since)
        last = runs[-1] if runs and runs[-1]["video"] == video and not runs[-1]["finished"] else None
        out.append({"video_id": video, "title": _title(course_id, video), "url": url, "stage": "", "state": "running",
                    "attempts": marker.get("attempts", 0) + stay.get("failures", 0), "truth": "recorded", "since_start_seconds": now - since,
                    "live_log_seconds": int(now - last["mtime"]) if last else None,
                    "waiting_for_model": bool(call), "waiting_seconds": int(now - call["since"]) if call else None,
                    "wait_model": f"{call['model']} · thinking {call['level']}" if call else None,
                    "wait_key": ("fallback key" if call["key"] else "primary key") if call else None,
                    "wait_limit_seconds": int(models.REQUEST_TIMEOUT_MS / 1000), "wait_longest_seconds": _longest_seen(call.get("step")) if call else None,
                    "reason": {"kind": "running", "ar": "Running now.", "raw": ""}, "next_ar": "", "next_seconds": None,
                    "history": history, "repeat": _repeat(history), "steps": _steps(dashboard._current_step())})
    for m in incomplete.all_markers(course_id):
        if m.get("state") != incomplete.PENDING or (out and out[0]["video_id"] == m["video_id"]):
            continue
        since = (stays.load(course_id, m["video_id"]) or {}).get("since") or m.get("since") or m.get("last_run", now)
        history = _history(m["video_id"], runs, False, since)
        left = max(0, int((m.get("next_try") or now) - now))
        total = incomplete.RETRY_DELAYS_MINUTES[min(int(m.get("attempts", 0)), len(incomplete.RETRY_DELAYS_MINUTES) - 1)] * 60
        words = ", ".join(m.get("words") or [])
        next_ar, next_seconds = _next(left, blocked_until)
        out.append({"video_id": m["video_id"], "title": m.get("title") or m["video_id"], "url": "", "stage": "",
                    "state": "waiting", "attempts": m.get("attempts", 0), "truth": "recorded",
                    "since_start_seconds": now - since, "waiting_for_model": False,
                    "reason": {"kind": "other", "raw": "", "ar": f"The lesson finished incomplete: {words}" if words else "The lesson finished incomplete and the word check did not run."},
                    "next_ar": next_ar, "next_seconds": next_seconds, "next_total_seconds": total if next_seconds is not None else None,
                    "history": history, "repeat": _repeat(history), "steps": _steps(2)})
    shown = {v["video_id"] for v in out} | {m["video_id"] for m in incomplete.all_markers(course_id)}
    for s in stays.all_stays(course_id):          # failed or cut off: waits for the person to run it again
        if s["video_id"] in shown or s.get("gave_up"):
            continue
        history = _history(s["video_id"], runs, False, s.get("since"))
        error = s.get("error")
        live = not error and runlock.busy().startswith("lesson")          # a run outside the listener (the CLI)
        reason = ({"kind": "running", "raw": "", "ar": "Running now."} if live else explain(error) if error else
                  {"kind": "other", "raw": "", "ar": "The run was interrupted (a restart, or the machine slept)."})
        total = int(stays.retry_delay(s.get("tries", 0)))
        next_ar, next_seconds = ("", None) if live else _next(max(0, int(s.get("last_run", now) + total - now)), blocked_until)
        out.append({"video_id": s["video_id"], "title": _title(course_id, s["video_id"]), "url": s.get("url", ""), "stage": "",
                    "state": "running" if live else "waiting" if error else "interrupted", "attempts": s.get("failures", 0),
                    "truth": "recorded", "since_start_seconds": now - s.get("since", now), "waiting_for_model": False,
                    "reason": reason, "next_ar": next_ar, "next_seconds": next_seconds,
                    "next_total_seconds": total if next_seconds is not None else None, "history": history, "repeat": _repeat(history), "steps": _steps(None)})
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
        used = max(per_model.values(), default=0)
        full = bool(chain) and all(per_model[m] >= budget or max(cooldowns.get(f"{m}|{kid}", 0), float(other_closed.get((kid, m), 0))) > now
                                   for m in chain)
        keys.append({"label": f"Key {i + 1}", "used": used, "budget": budget, "models": per_model,
                     "full": full,
                     "flagged_until": _minute_iso(min(u for u in until if u > now)) if any(u > now for u in until) else None})
    if os.environ.get("GEMINI_KEYS_FILE"):   # keys are used last-first; show them in the shared file's order
        keys.reverse()
        for n, k in enumerate(keys, 1):
            k["label"] = f"Key {n}"
    held = [k["flagged_until"] for k in keys if k["full"] and k["flagged_until"]]
    return {"keys": keys, "used": sum(sum(k["models"].values()) for k in keys), "budget": budget * len(keys) * max(len(chain), 1), "models": chain,
            "shared": bool(os.environ.get("GEMINI_KEYS_FILE")), "partial": partial,
            "blocked_until": min(held) if keys and len(held) == len(keys) else None,
            "reset_in_seconds": int(hist["reset"] - now),
            "reset_at": _minute_iso(hist["reset"])}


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


def _minute_iso(ts: float) -> str:
    return datetime.fromtimestamp(round(ts / 60) * 60).isoformat(timespec="minutes")


def _dur_ar(seconds: float) -> str:
    n = int(seconds // 60)
    if n < 1:
        return "less than a minute"
    return "1 minute" if n == 1 else f"{n} minutes"


def _waiting_now(videos: list) -> dict | None:
    for v in videos:
        if v.get("state") != "running" or not v.get("waiting_for_model") or v.get("waiting_seconds") is None:
            continue
        waited, longest = v["waiting_seconds"], v.get("wait_longest_seconds")
        rp = v.get("repeat") or {}
        slow = bool(longest) and waited > longest
        repeated = (rp.get("count") or 0) >= REPEAT_ACTION_COUNT and not rp.get("needs_you")
        if not (slow or repeated):
            continue
        return {"level": "attention", "ar": f"Waiting for Google for {_dur_ar(waited)}. Nothing is needed from you.",
                "sub": f"Before that: {rp['ar']}, {rp['count']} times in a row" if repeated else ""}
    return None


def overall(a: dict) -> dict:
    """Same order and rules as the life-compass page."""
    health = a.get("health") or []
    if health:
        more = "" if len(health) == 1 else (" (and one more problem)" if len(health) == 2 else f" (and {len(health) - 1} more problems)")
        return {"level": "action", "ar": "Needs your attention: " + str(health[0]) + more}
    if a.get("abandoned"):
        return {"level": "action", "ar": f"Needs your attention: the system gave up on {len(a['abandoned'])} job(s) (details below)."}
    videos = a.get("videos") or []
    repeated = [v for v in videos if ((v.get("repeat") or {}).get("count") or 0) >= REPEAT_ACTION_COUNT]
    current = _waiting_now(videos)
    if current and not any((v.get("repeat") or {}).get("needs_you") for v in repeated):
        return current
    if repeated:
        rp = repeated[0]["repeat"]
        return {"level": "action" if rp.get("needs_you") else "attention",
                "ar": f"{'Needs your attention: ' if rp.get('needs_you') else ''}Same failure {rp['count']} times in a row: {rp['ar']} {rp.get('tail', '')}"}
    quota = a.get("quota") or {}
    keys = quota.get("keys") or []
    shut = bool(quota.get("blocked_until")) or (bool(keys) and all(k.get("full") for k in keys))
    if any(v.get("state") != "running" for v in videos):
        if shut:
            return {"level": "attention", "ar": "Paused: the daily quota is used up; it continues after the reset."}
        return {"level": "attention", "ar": "An incomplete lesson is waiting for the automatic retry."}
    running = [v for v in videos if v.get("state") == "running"]
    if any(v.get("waiting_for_model") and v.get("wait_longest_seconds") and v.get("waiting_seconds")
           and v["waiting_seconds"] > v["wait_longest_seconds"] for v in running):
        return {"level": "attention", "ar": "Waiting for Google longer than ever before."}
    if shut:
        return {"level": "attention", "ar": "Quota is closed on every key; a new lesson will wait for the reset."}
    tasks = a.get("tasks") or []
    late = [t for t in tasks if t.get("state") == "stale"]
    if late:
        if len(late) == len(tasks):
            return {"level": "attention", "ar": "Every background task is late, most likely the machine was asleep; they catch up when it wakes."}
        return {"level": "attention", "ar": f"Task “{late[0].get('ar')}” is overdue."}
    if running:
        v = running[0]
        step = next((s.get("ar") for s in v.get("steps") or [] if s.get("state") == "current"), "")
        if v.get("waiting_for_model"):
            return {"level": "running", "ar": "Working on a lesson: waiting for Google" + (f" ({step})" if step else "")}
        return {"level": "running", "ar": "Working on a lesson now" + (f": {step}" if step else "")}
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
    part("videos", lambda: _videos(course.id, runs, (a["quota"] or {}).get("blocked_until")))
    part("lessons", lambda: dashboard._cached("lessons:" + course.id, 30, lambda: dashboard._lessons(course)))

    def tasks():
        rows = dashboard._cached("tasks", 60, dashboard._tasks)
        if rows is None:
            raise OSError("Could not read the scheduled tasks")
        state = {"failed": "stale", "missing": "stale", "off": "stale"}
        return [{"key": r["name"], "ar": r["name"], "state": state.get(r["state"], r["state"]), "why": r["state"],
                 "age_seconds": now - datetime.fromisoformat(r["last"]).timestamp() if r["last"] else None} for r in rows]

    part("tasks", tasks)
    part("background", lambda: _background(now, a["videos"]))
    part("health", lambda: [f"Task “{t['ar']}” " + {"failed": "failed", "missing": "is not registered", "off": "is disabled"}[t["why"]]
                            for t in a["tasks"] if t["state"] == "stale"] + health.open_texts())
    part("abandoned", lambda: [
        {"video_id": m["video_id"], "title": m.get("title"), "kind": m["state"], "attempts": m.get("attempts", 0),
         "note": m.get("reason", ""), "age_seconds": now - m.get("last_run", now),
         "reason": {"ar": ", ".join(m.get("words") or [])}}
        for m in incomplete.all_markers(course.id)
        if m.get("state") != incomplete.PENDING and now - m.get("last_run", now) <= ABANDONED_SHOW_SECONDS] + [
        {"video_id": s["video_id"], "title": _title(course.id, s["video_id"]), "kind": "video", "attempts": s.get("retries", 0),
         "note": "", "age_seconds": now - s.get("last_run", now), "reason": {"ar": explain(s.get("error") or "")["ar"]}}
        for s in stays.all_stays(course.id) if s.get("gave_up") and now - s.get("last_run", now) <= ABANDONED_SHOW_SECONDS])

    def recent():
        out = []
        for r in ((a["lessons"] or {}).get("recent") or []):
            vid = r["video_id"]
            last = next((x for x in reversed(runs) if x["video"] == vid and x["outcome"].startswith("ok (added")), None)
            out.append({"title": f"#{r['no']} {r['title']}", "cards": r["cards"], "ok": True, "at": r["when"],
                        "warnings_info": [explain_warning(w) for w in (last or {}).get("warnings", [])]})
        return out

    part("recent", recent)
    a["overall"] = overall(a)
    return a


def change_signature(course_id: str) -> tuple:
    files = [dashboard.LOG, models.COOLDOWN_FILE] + sorted((LOGS_DIR / course_id).glob("2*.log"))[-3:]
    files += sorted(incomplete.INCOMPLETE_DIR.glob("*/*.json")) + sorted(stays.STAYS_DIR.glob("*/*.json"))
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
