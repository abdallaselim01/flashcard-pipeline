"""How long the project keeps what it accumulates, in one table -- and the weekly job that applies it (scripts/scheduled_backup.py).

Nothing is ever deleted outright: what falls outside a rule goes to the Windows Recycle Bin. A rule keeps the `keep` newest entries
whatever their age, and recycles an older entry only once it is also older than `min_age_days`. The rules only match entries that
carry their own stamp or kind (a stamped backup folder, a per-run log folder, an audit report); anything else in those folders is
never touched.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_STAMPED = re.compile(r"^\d{8}_\d{6}_")


@dataclass(frozen=True)
class Rule:
    name: str
    folders: Callable[[Path], list[Path]]   # the folders to look in, given the project root
    matches: Callable[[Path], bool]         # which entries of those folders the rule governs
    keep: int                               # this many newest entries are always kept
    min_age_days: int = 0                   # beyond `keep`, an entry must also be at least this old to be recycled


def _course_log_dirs(root: Path) -> list[Path]:
    logs = root / "logs"
    return [p for p in logs.iterdir() if p.is_dir() and p.name != "tasks"] if logs.is_dir() else []


def _unservable_cache_entry(p: Path) -> bool:
    """An answer in data/ai_cache that the gateway would never hand back: the one that produced it is not in the model chain (or is not
    named at all, as in the oldest entries). The same test as gateway._Models.generate_content, so "obsolete" is derived from the
    chain as it is NOW: add a model to the chain and its stored answers count again."""
    if not (p.is_file() and p.suffix == ".json"):
        return False
    try:
        model = json.loads(p.read_text(encoding="utf-8")).get("model")
    except (OSError, ValueError, AttributeError):
        return True        # unreadable: nothing could ever be served from it
    from .models import _base_chain
    return model not in _base_chain()


RULES = (
    Rule("leftover scratch files (a run that was cut off)", lambda r: [r / "data" / "tmp"], lambda p: True, keep=0, min_age_days=2),
    Rule("weekly Anki backups", lambda r: [r / "backups"], lambda p: p.is_dir() and p.name.endswith("_scheduled_weekly"), keep=8),
    Rule("code snapshots", lambda r: [r / "backups"], lambda p: p.is_dir() and p.name.startswith("code_before_"), keep=3),
    Rule("operation Anki backups", lambda r: [r / "backups"],
         lambda p: p.is_dir() and bool(_STAMPED.match(p.name)) and not p.name.endswith("_scheduled_weekly"), keep=10, min_age_days=60),
    Rule("per-run logs and audit folders", _course_log_dirs, lambda p: True, keep=40, min_age_days=30),
    Rule("card audit reports", lambda r: [r / "data" / "audit_cards"], lambda p: p.is_file() and p.name.startswith("audit_") and p.suffix == ".json",
         keep=10, min_age_days=30),
    # a grace period of two weeks, in case a model is taken out of the chain and put back
    Rule("AI-cache answers no model in the chain can serve", lambda r: [r / "data" / "ai_cache"], _unservable_cache_entry, keep=0, min_age_days=14),
)


def recycle(path: Path) -> None:
    """Send a file or a folder to the Recycle Bin (never a permanent delete)."""
    method = "DeleteDirectory" if path.is_dir() else "DeleteFile"
    script = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
              f"[Microsoft.VisualBasic.FileIO.FileSystem]::{method}('{str(path).replace(chr(39), chr(39) * 2)}', 'OnlyErrorDialogs', 'SendToRecycleBin')")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), capture_output=True)


def plan(root: Path = PROJECT_ROOT, now: float | None = None) -> list[tuple[str, Path]]:
    """(rule name, entry) for everything the rules would recycle now, oldest first within each rule."""
    now = time.time() if now is None else now
    out: list[tuple[str, Path]] = []
    for rule in RULES:
        for folder in rule.folders(root):
            if not folder.is_dir():
                continue
            entries = sorted((p for p in folder.iterdir() if rule.matches(p)), key=lambda p: p.stat().st_mtime, reverse=True)
            for p in entries[rule.keep:]:
                if now - p.stat().st_mtime >= rule.min_age_days * 86400:
                    out.append((rule.name, p))
    return out


def prune(root: Path = PROJECT_ROOT, now: float | None = None, recycler: Callable[[Path], None] = recycle, log=print) -> int:
    """Recycle what plan() lists; returns how many entries went to the Recycle Bin."""
    doomed = plan(root, now)
    for rule_name, p in doomed:
        log(f"  Recycling ({rule_name}): {p.relative_to(root)}")
        recycler(p)
    return len(doomed)
