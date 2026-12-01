"""
Opens the most recently generated cycle-review sheet in the default
browser -- the target of the "Latest Review" desktop shortcut, so
there's no need to remember the file path or the current cycle number.

    python scripts/open_latest_review.py [course_id]
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from flashcards.courses import DEFAULT_COURSE_ID  # noqa: E402 (needs the sys.path line above)

COURSE_ID = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_COURSE_ID
REVIEWS_DIR = Path(__file__).resolve().parent.parent / "data" / "reviews" / COURSE_ID


def main() -> int:
    if not REVIEWS_DIR.is_dir():
        print(f"No reviews yet for '{COURSE_ID}' ({REVIEWS_DIR} doesn't exist).")
        return 1
    sheets = sorted(REVIEWS_DIR.glob("cycle_*.html"))
    if not sheets:
        print(f"No review sheets found in {REVIEWS_DIR}.")
        return 1
    latest = sheets[-1]  # zero-padded cycle_NN names sort chronologically
    print(f"Opening {latest}")
    os.startfile(latest)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
