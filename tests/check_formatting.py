r"""Formatting check against tests/reference/formatting_best_practices.md. Read-only: AnkiConnect queries only, no AI calls.
Usage:  python tests\check_formatting.py [deck]      (default deck: English::Course)
The checks live in src/flashcards/formatting_check.py: the pipeline runs them after every lesson too."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from flashcards.formatting_check import DEFAULT_MODEL, check_formatting  # noqa: E402

DECK = sys.argv[1] if len(sys.argv) > 1 else "English::Course"
results, notes = check_formatting(DECK, DEFAULT_MODEL)
print(f"deck: {DECK} | notes: {notes}")
for i, s, d in results:
    print(f"{i}  {s:10} {d}")
