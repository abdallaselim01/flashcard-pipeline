"""
Weekly general-purpose backup of the Anki collection -- independent of
the bulk-edit scripts' own pre-write backups (audit_cards.py, dedupe_rule_sections.py, ...;
each fires only right before it edits existing notes). This one exists
just so a recent snapshot of the collection always exists no matter what
you were doing that week (normal daily use, not just running a migration
script) -- registered as a weekly Scheduled Task by scripts/register_tasks.py
(see src/flashcards/tasks.py).

Retention: after the backup, the weekly job applies src/flashcards/retention.py -- the one table of how long backups, code
snapshots, per-run logs and audit reports are kept. What falls outside it goes to the Recycle Bin, never a permanent delete.
"""
from __future__ import annotations

import sys
from pathlib import Path

from flashcards.tasklog import log_to_file_when_silent  # noqa: E402

# Under pythonw.exe (silent scheduled runs) there is no console: print to logs/tasks/<script>.log instead.
log_to_file_when_silent(__file__)

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from flashcards.anki import backup_collection, verify_sqlite_file
from flashcards.notify import send_toast
from flashcards.retention import prune

_REASON = "scheduled_weekly"


def main() -> int:
    print(f"Backing up Anki collection (reason={_REASON}) ...")
    dest = backup_collection(reason=_REASON, log=print)

    if dest is None:
        print("X Backup failed -- see messages above.")
        send_toast("Weekly backup FAILED", "Could not back up the Anki collection -- check the machine.", ok=False)
        return 1

    # The backup is only worth having if the copy opens and passes SQLite's own check: verify it here, independently.
    problems = [f"{p.parent.name}: {err}" for p in Path(dest).glob("*/collection.anki2") if (err := verify_sqlite_file(str(p)))]
    if problems:
        print("X Backup written but NOT verified: " + "; ".join(problems))
        send_toast("Weekly backup NOT verified", "The backup copy failed its integrity check -- see logs/tasks/scheduled_backup.log.", ok=False)
        return 1

    removed = prune(log=print)
    print(f"OK Backup complete and verified: {dest}" + (f" (recycled {removed} old item(s))" if removed else ""))
    send_toast("Weekly backup complete", "Anki collection backed up and verified.", ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
