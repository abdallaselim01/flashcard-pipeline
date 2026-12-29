"""The operational numbers (batch sizes, retries, timeouts, limits) live in settings.json at the project root.

The file is the only source of the values (no second set of defaults in the code); SCHEMA only validates it: a missing, unknown,
mistyped or out-of-range key is an error that names the key. The listener watches the file like its own code: it restarts itself
when idle to pick up a change, and keeps running on the previous values while the file is invalid. Every other job is a new
process, so it reads the current file when it starts.
"""
from __future__ import annotations

import json
from pathlib import Path

SETTINGS_PATH = Path(__file__).resolve().parents[2] / "settings.json"

# key: (type, minimum, maximum); a float setting also accepts a whole number
SCHEMA = {
    "arabic_check.max_words": (int, 1, 20),
    "lessons.cycle_size": (int, 1, 100),
    "coverage.batch": (int, 1, 500),
    "coverage.rounds": (int, 1, 10),
    "extraction.completeness_rounds": (int, 0, 10),
    "gateway.rate_limit_max_wait_seconds": (float, 0, 3600),
    "gateway.overload_pause_seconds": (float, 0, 600),
    "gateway.bad_output_passes": (int, 1, 20),
    "gateway.xhigh_attempts": (int, 0, 10),
    "cards.max_teacher_examples": (int, 0, 20),
    "listener.code_check_interval_seconds": (float, 1, 3600),
    "listener.retry_check_interval_seconds": (float, 1, 86400),
    "meaning_repair.rounds": (int, 1, 10),
    "meaning_repair.batch": (int, 1, 500),
    "models.min_cooldown_seconds": (float, 0, 3600),
    "models.request_timeout_ms": (int, 1000, 7200000),
    "proofread.batch_size": (int, 1, 500),
    "review.patterns_per_cycle": (int, 0, 20),
    "review.max_reminders": (int, 0, 60),
    "runlock.timeout_seconds": (float, 1, 86400),
    "status.recent_show": (int, 1, 20),
    "retry.max_attempts": (int, 1, 1000),
    "retry.base_delay_seconds": (float, 1, 86400),
    "retry.max_delay_seconds": (float, 1, 86400),
}


def load(path: Path = SETTINGS_PATH) -> dict:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{Path(path).name} cannot be read: {error}") from None
    if not isinstance(raw, dict) or not all(isinstance(v, dict) for v in raw.values()):
        raise ValueError("settings.json must be an object of sections")
    flat = {f"{section}.{name}": value for section, entries in raw.items() for name, value in entries.items()}
    unknown, missing = sorted(set(flat) - set(SCHEMA)), sorted(set(SCHEMA) - set(flat))
    if unknown or missing:
        raise ValueError(f"settings.json: unknown keys {unknown}, missing keys {missing}")
    for key, (kind, low, high) in SCHEMA.items():
        value = flat[key]
        accepted = (int, float) if kind is float else (int,)
        if isinstance(value, bool) or not isinstance(value, accepted) or not low <= value <= high:
            raise ValueError(f"settings.json: {key} must be a {kind.__name__} from {low} to {high}, not {value!r}")
    return flat


_VALUES = load()


def get(key: str):
    return _VALUES[key]
