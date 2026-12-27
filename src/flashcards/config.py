"""The one place that reads the project's .env.

Every entry point (the listener, the CLI, the scheduled scripts) calls load_env() instead of its own load_dotenv():
python-dotenv's default never replaces a variable that already exists in the process environment, so a stale or EMPTY
GEMINI_API_KEY left in the Windows user environment silently beat the key in .env (and an empty one dropped the primary
key, leaving only the fallback). Here the project's .env always wins, and it is read from the project folder whatever the
working directory is.
"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
TMP_DIR = PROJECT_ROOT / "data" / "tmp"   # all scratch files stay inside the project
KEY_NAMES = ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK") + tuple(f"GEMINI_API_KEY_{n}" for n in range(3, 21))

# The listener (the bookmarklet's local server). Written once, here: listener.py, the review page, wipe.py and the listener guard
# all read these. (The bookmarklet in the README carries the same port in its URL: change it there too if this ever changes.)
LISTENER_HOST = "127.0.0.1"
LISTENER_PORT = 8934


def load_env() -> list[str]:
    """Load .env with override, so it is the single source of truth. Returns the names of variables whose non-empty value
    inherited from the OS differed from .env (they are replaced), for the caller to log if it wants to."""
    from dotenv import dotenv_values, load_dotenv

    wanted = {k: v for k, v in dotenv_values(ENV_PATH).items() if v is not None}
    replaced = [k for k, v in wanted.items() if os.environ.get(k) not in (None, "", v)]
    load_dotenv(ENV_PATH, override=True)
    load_shared_keys()
    return replaced


def load_shared_keys() -> None:
    """With GEMINI_KEYS_FILE set in .env, the Gemini keys come from that file (another project's .env) and from nowhere else,
    so both projects share one list. They are taken in REVERSE order: the other project starts at its first key and this one
    at its last, so the two rarely hit the same key at once. A missing or empty file leaves no key, which fails visibly."""
    from dotenv import dotenv_values

    source = os.environ.get("GEMINI_KEYS_FILE", "").strip()
    if not source:
        return
    values = dotenv_values(PROJECT_ROOT / source)
    order = ["GEMINI_API_KEY", "GEMINI_API_KEY_BACKUP"] + [f"GEMINI_API_KEY_{n}" for n in range(3, 21)]
    keys = list(dict.fromkeys(v.strip() for n in order if (v := values.get(n)) and v.strip()))[::-1]
    for name in [n for n in os.environ if n.startswith("GEMINI_API_KEY")]:
        del os.environ[name]
    os.environ.update(zip(KEY_NAMES, keys))


def describe_keys() -> str:
    """Which Gemini keys are loaded, by the same 8-character id the cool-down file uses (never the key itself)."""
    from .models import _key_id

    parts = []
    for name in KEY_NAMES:
        value = os.environ.get(name, "").strip()
        if not value and name != KEY_NAMES[0]:
            continue
        parts.append(f"{name}={_key_id(value) if value else '(empty)'}")
    return ", ".join(parts)
