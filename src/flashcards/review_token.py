"""A per-install secret that the review sheets carry. A sheet opened from disk calls the listener with Origin "null", which a
sandboxed frame on any website can send too; the token tells the two apart."""
from __future__ import annotations

import secrets
from pathlib import Path


def token(root: Path) -> str:
    path = Path(root) / ".token"
    try:
        value = path.read_text(encoding="ascii").strip()
    except OSError:
        value = ""
    if not value:
        path.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_urlsafe(24)
        path.write_text(value, encoding="ascii")
    return value
