"""Pass every lesson, in order, through the pipeline again (from its saved audio transcript).

`replay` re-extracts a lesson with the course prompt and adds only what is NEW (the pipeline decides what
deserves a card; every guard of the normal flow applies; a duplicate is simply ignored). Each run also saves
what it extracted (data/audit_audio/extractions/), and scripts/compare_extraction.py then sets those
snapshots against the cards in Anki: whatever is in Anki but is no longer extracted from the audio is what
to review. Nothing here touches the lesson audio or the saved transcripts.

A replay of a lesson whose prompts, API settings and transcript are unchanged costs no Gemini call: every call is
answered from the AI cache (gateway.py). A lesson that did change costs about 8 calls and the free tier allows 20 per
model per day, so a day covers a few of those: this driver goes lesson by lesson and STOPS at the first failure (the
usual one: the daily quota). Run it again and the lessons already done cost nothing, so it carries on from where it
stopped -- there is no progress file to go stale (after a wipe, for one).

    python scripts/replay_missing.py                      # lessons 1..N in order
    python scripts/replay_missing.py --lessons 10,1,4     # only these, in this order
"""
from __future__ import annotations

import argparse
import datetime
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
_QUOTA = re.compile(r"RESOURCE_EXHAUSTED|GenerateRequestsPerDay|\b429\b")
_ADDED = re.compile(r"Added (\d+) new cards?, skipped (\d+) duplicates?")


def log(msg: str = "") -> None:
    print(msg, flush=True)


def quota_exhausted(output: str) -> bool:
    return bool(_QUOTA.search(output))


def added_and_skipped(output: str) -> tuple[int, int] | None:
    m = _ADDED.search(output)
    return (int(m.group(1)), int(m.group(2))) if m else None


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--lessons", help="lesson numbers, comma separated, in the order to run (default: all, in order)")
    ap.add_argument("--course", help="course id (default: the project's default course)")
    args = ap.parse_args()

    from flashcards.config import load_env

    load_env()
    from flashcards import archive
    from flashcards.courses import DEFAULT_COURSE_ID

    course_id = args.course or DEFAULT_COURSE_ID
    order = archive.ordered_lessons(course_id)
    (ROOT / "logs").mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    numbers = [int(x) for x in args.lessons.split(",") if x.strip()] if args.lessons else list(range(1, len(order) + 1))
    for n in numbers:
        vid = order[n - 1].video_id
        log(f"[L{n}] replaying {vid} ...")
        proc = subprocess.run([sys.executable, "-u", "-m", "flashcards.cli", "replay", vid, course_id],
                              cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")  # no overall limit: every model call has its own
        output = (proc.stdout or "") + (proc.stderr or "")
        (ROOT / "logs" / f"replay_L{n}_{stamp}.txt").write_text(output, encoding="utf-8")
        counts = added_and_skipped(output)
        if proc.returncode != 0:
            why = "the daily Gemini quota is used up" if quota_exhausted(output) else "see the log"
            log(f"[L{n}] FAILED (exit {proc.returncode}): {why}. Stopping; run again later and it carries on.")
            return 1
        log(f"[L{n}] done: " + (f"added {counts[0]}, skipped {counts[1]} duplicates" if counts else "no new cards line in the log"))
    log("All requested lessons are done.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
