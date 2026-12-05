"""Per-run AUDIT TRAIL: the full record of one lesson run, kept next to the run's text log.

logs/<course>/<stamp>.log          the readable timeline (what the pipeline said, with timings)
logs/<course>/<stamp>_audit/       everything behind it, in the order it happened:
    00_README.txt                  what each file is
    00_environment.json            code hashes, models, cooldowns, flags, process -- what exactly ran
    events.jsonl                   one JSON line per event (live-tailable): attempts, decisions, pushes
    NN_<name>.txt|json             an input, a prompt, a raw model answer, a decision table, a final card

Rule: nothing here may ever break or slow the pipeline. Every function swallows its own errors, and does
nothing when no run is active (tests, scripts)."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()
_dir: Path | None = None
_t0 = 0.0
_seq = 0

ROOT = Path(__file__).resolve().parent.parent.parent

_README = """AUDIT TRAIL OF ONE RUN (read in this order)
00_environment.json   exactly which code / models / cooldowns / flags this run used
events.jsonl          every event in time order (t = seconds since the run started)
01_*                  the lesson as the pipeline received it (title, transcript)
NN_<stage>_request    what was SENT to the model: system prompt, schema, the exact input text
NN_<stage>_response   what CAME BACK: model used, every attempt (seconds, cache hit, tokens, errors), raw text, parsed result
NN_section_<name>     the exact lines each stage was given
decisions in events   per entry: the model's raw entry -> the card we built -> every check and why it flagged
NN_final_items/rules  what the extraction produced, before Anki
NN_anki_*             what was sent to Anki (fields, tags, audio), and what Anki answered (note ids)
Nothing is dropped because a check said so: flags only.
"""


def init(run_dir: Path, **meta) -> None:
    global _dir, _t0, _seq
    try:
        with _lock:
            run_dir.mkdir(parents=True, exist_ok=True)
            _dir, _t0, _seq = run_dir, time.monotonic(), 0
            (run_dir / "00_README.txt").write_text(_README, encoding="utf-8")
            save_raw("00_environment.json", json.dumps(_environment(meta), ensure_ascii=False, indent=2, default=str))
            event("run_started", **meta)
    except Exception:  # noqa: BLE001
        _reset()


def _reset() -> None:
    global _dir
    _dir = None


def _sha(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return "?"


def _environment(meta: dict) -> dict:
    env: dict = {"started": datetime.now().isoformat(), "pid": os.getpid(), "python": sys.version.split()[0],
                 "platform": platform.platform(), "meta": meta}
    try:
        files = sorted((ROOT / "src" / "flashcards").rglob("*.py"))
        env["code"] = {str(p.relative_to(ROOT)): {"sha12": _sha(p), "mtime": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                                                  "bytes": p.stat().st_size} for p in files}
    except Exception as e:  # noqa: BLE001
        env["code_error"] = repr(e)
    env["flags"] = {k: os.environ.get(k) for k in ("FLASHCARDS_AI_CACHE", "PYTHONPATH") if os.environ.get(k) is not None}
    try:
        from .gateway import cache_enabled, settings_signature
        env["flags"]["AI_CACHE_effective"] = "1" if cache_enabled() else "0"
        env["flags"]["API_SETTINGS_signature"] = settings_signature()
    except Exception:  # noqa: BLE001
        env["flags"]["AI_CACHE_effective"] = os.environ.get("FLASHCARDS_AI_CACHE", "1")
    try:
        from .config import describe_keys
        env["gemini_keys"] = describe_keys()
    except Exception as e:  # noqa: BLE001
        env["gemini_keys_error"] = repr(e)
    try:
        cd = ROOT / "data" / "model_cooldowns.json"
        env["model_cooldowns"] = json.loads(cd.read_text(encoding="utf-8")) if cd.exists() else None
    except Exception as e:  # noqa: BLE001
        env["model_cooldowns_error"] = repr(e)
    try:
        from .models import get_chain
        env["model_chain_default"] = list(get_chain())
    except Exception as e:  # noqa: BLE001
        env["model_chain_error"] = repr(e)
    return env


def _next_prefix() -> str:
    global _seq
    _seq += 1
    return f"{_seq:02d}"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_")[:80] or "item"


def save_raw(filename: str, text: str) -> None:
    if _dir is None:
        return
    try:
        with _lock:
            (_dir / filename).write_text(text, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 -- auditing never breaks a lesson, but the failure is said
        print(f"    note: audit file {filename} not written: {type(e).__name__}: {e}")


def save(name: str, obj) -> None:
    """A numbered file: .txt for text, .json for anything else (pydantic models and dataclasses included)."""
    if _dir is None:
        return
    try:
        with _lock:
            prefix = _next_prefix()
            if isinstance(obj, str):
                (_dir / f"{prefix}_{_safe(name)}.txt").write_text(obj, encoding="utf-8")
            else:
                (_dir / f"{prefix}_{_safe(name)}.json").write_text(
                    json.dumps(_plain(obj), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _plain(o):
    if hasattr(o, "model_dump"):
        return o.model_dump()
    if hasattr(o, "__dataclass_fields__"):
        import dataclasses
        return {k: _plain(v) for k, v in dataclasses.asdict(o).items()}
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_plain(x) for x in o]
    return o


def event(kind: str, /, **data) -> None:
    """One line of events.jsonl, flushed at once, so a hung or crashed run still shows how far it got."""
    if _dir is None:
        return
    try:
        rec = {"t": round(time.monotonic() - _t0, 2), "at": datetime.now().strftime("%H:%M:%S"), "event": kind, **_plain(data)}
        with _lock:
            with open(_dir / "events.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:  # noqa: BLE001
        pass