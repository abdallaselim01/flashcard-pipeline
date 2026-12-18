"""Masks secret shapes in text that is about to be written to a log (a Telegram bot token, a Google API key).

Applied where the logs are written, so no call site has to remember it: a request URL or an exception message can embed a key.
"""
from __future__ import annotations

import re

_PATTERNS = [
    (re.compile(r"bot\d{6,}:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    (re.compile(r"AIza[0-9A-Za-z_-]{30,}"), "<redacted-google-key>"),
    (re.compile(r"\bAQ\.[0-9A-Za-z_-]{30,}"), "<redacted-google-key>"),
]


def redact(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingStream:
    """Wraps a text stream; every write is redacted first. Everything else is the inner stream's."""

    def __init__(self, inner):
        self._inner = inner

    def write(self, s):
        self._inner.write(redact(s) if isinstance(s, str) else s)
        return len(s) if s is not None else 0

    def __getattr__(self, name):
        return getattr(self._inner, name)
