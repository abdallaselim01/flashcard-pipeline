"""Find lesson audio that is stored MORE THAN ONCE and send the surplus copies to the Recycle Bin.

One video's audio is kept exactly once. The same video in two course folders (a lesson triggered under the
wrong course, a test course re-downloading a lesson the real course already has) is a mistake, not a feature:
the second copy is dead weight. A lesson's only copy is NEVER touched -- this script refuses to remove a copy
unless another copy with the very same bytes stays.

For each video found in more than one folder:
  * the copies must be byte-identical (sha256), otherwise nothing is touched;
  * the copy an archive row points at (archive.audio_archive_path) is the one that stays; the others are
    surplus. If more than one copy is pointed at, the rows must be repointed first: nothing is touched;
  * a surplus copy goes to the Recycle Bin together with its .json sidecar (never a permanent delete).

DRY RUN by default.

    python scripts/dedupe_audio.py
    python scripts/dedupe_audio.py --apply
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def log(msg: str = "") -> None:
    print(msg, flush=True)


def plan_duplicates(groups: dict[str, list[dict]]) -> list[dict]:
    """Pure. groups: {video_id: [{"path", "course", "sha", "referenced"}, ...]}.
    Returns [{"video_id", "keep", "recycle": [paths], "skip": reason | None}] for the videos stored twice or more.
    Invariant: `keep` is never in `recycle`, so a lesson never loses its last copy."""
    plan = []
    for vid, copies in sorted(groups.items()):
        if len(copies) < 2:
            continue
        if len({c["sha"] for c in copies}) > 1:
            plan.append({"video_id": vid, "keep": None, "recycle": [], "skip": "the copies differ in content: not touched"})
            continue
        referenced = [c for c in copies if c["referenced"]]
        if len(referenced) > 1:
            plan.append({"video_id": vid, "keep": None, "recycle": [],
                         "skip": "more than one copy is pointed at by an archive row: repoint the rows first"})
            continue
        keep = referenced[0] if referenced else sorted(copies, key=lambda c: c["course"])[0]
        plan.append({"video_id": vid, "keep": keep["path"], "recycle": [c["path"] for c in copies if c is not keep], "skip": None})
    return plan


def stored_more_than_once() -> dict[str, list[Path]]:
    """Cheap check (no hashing): video id -> the audio files it has, only for videos with more than one."""
    from flashcards import archive

    by_vid: dict[str, list[Path]] = defaultdict(list)
    if archive.AUDIO_ARCHIVE_DIR.exists():
        for p in sorted(archive.AUDIO_ARCHIVE_DIR.glob("*/*.mp3")):
            if p.stat().st_size > 0:
                by_vid[p.stem].append(p)
    return {v: ps for v, ps in by_vid.items() if len(ps) > 1}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _recycle(path: Path) -> None:
    full = path.resolve()
    if ROOT not in full.parents:
        raise RuntimeError(f"refusing to touch a file outside the project: {full}")
    ps = ("Add-Type -AssemblyName Microsoft.VisualBasic; "
          "[Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile('" + str(full).replace("'", "''") + "','OnlyErrorDialogs','SendToRecycleBin')")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    from flashcards import archive

    groups: dict[str, list[dict]] = {}
    for vid, paths in stored_more_than_once().items():
        copies = []
        for p in paths:
            rec = archive.get_lesson(p.parent.name, vid)
            pointed = bool(rec and rec.audio_archive_path and Path(rec.audio_archive_path).resolve() == p.resolve())
            copies.append({"path": str(p), "course": p.parent.name, "sha": _sha256(p), "referenced": pointed})
        groups[vid] = copies
    plan = plan_duplicates(groups)
    if not plan:
        log("No audio is stored twice.")
        return 0
    for item in plan:
        log(f"  {item['video_id']}")
        if item["skip"]:
            log(f"     SKIP: {item['skip']}")
            continue
        log(f"     keep    : {item['keep']}")
        for r in item["recycle"]:
            log(f"     recycle : {r}  (+ its .json sidecar)")
    todo = [i for i in plan if not i["skip"]]
    if not args.apply:
        log(f"\n{len(todo)} video(s) with a surplus copy. Dry run -- nothing changed. Re-run with --apply.")
        return 0
    for item in todo:
        keep = Path(item["keep"])
        for r in item["recycle"]:
            r = Path(r)
            # last look right before touching anything: the copy that stays exists and is the same bytes
            if not keep.exists() or keep.stat().st_size == 0 or _sha256(keep) != _sha256(r):
                log(f"  REFUSED {r}: the copy that should stay is missing or different")
                continue
            _recycle(r)
            side = r.with_suffix(".json")
            if side.exists():
                _recycle(side)
            log(f"  moved to the Recycle Bin: {r}")
        assert keep.exists(), "the kept copy vanished"
    log("Done: every video still has its audio.")
    return 0


if __name__ == "__main__":
    import sys as _sys

    from flashcards.runlock import run_locked_main

    raise SystemExit(run_locked_main("dedupe_audio", main, enabled="--apply" in _sys.argv))
