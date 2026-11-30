"""The two language settings of the pipeline, so it can be adapted without editing prompts (see docs/CUSTOMIZE.md).

TARGET_LANGUAGE      the language the lessons teach: any Latin-script language (default English).
EXPLANATION_DIALECT  optional dialect of the explanation language, Arabic (for example "Levantine"); empty = plain Arabic.
Both are read from .env. The explanation language itself is Arabic: right-to-left layout and the Arabic text checks are built in.
"""
from __future__ import annotations

import os

from . import config  # noqa: F401  (loads .env before the values are read)

TARGET_LANGUAGE = os.environ.get("TARGET_LANGUAGE", "").strip() or "English"
EXPLANATION_DIALECT = os.environ.get("EXPLANATION_DIALECT", "").strip()
SPOKEN = f"{EXPLANATION_DIALECT} Arabic".strip()


def localize(text: str) -> str:
    """Fills {target} and {spoken} in a prompt or a label (plain replacement: other braces stay as they are)."""
    return text.replace("{target}", TARGET_LANGUAGE).replace("{spoken}", SPOKEN)
