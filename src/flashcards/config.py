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
KEY_NAMES = ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK")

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
    return replaced


def describe_keys() -> str:
    """Which Gemini keys are loaded, by the same 8-character id the cool-down file uses (never the key itself)."""
    from .models import _key_id

    parts = []
    for name in KEY_NAMES:
        value = os.environ.get(name, "").strip()
        parts.append(f"{name}={_key_id(value) if value else '(empty)'}")
    return ", ".join(parts)
