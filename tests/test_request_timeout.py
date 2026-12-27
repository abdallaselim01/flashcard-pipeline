"""One timeout for every model call: models.REQUEST_TIMEOUT_MS (a limit for a model that hangs; any answer ends the wait)."""
import re
from pathlib import Path

from flashcards import models

ROOT = Path(__file__).resolve().parent.parent


def test_the_limit_is_20_minutes():
    assert models.REQUEST_TIMEOUT_MS == 1_200_000


def test_no_model_call_hardcodes_its_own_timeout():
    offenders = []
    for folder in ("src", "scripts"):
        for p in (ROOT / folder).rglob("*.py"):
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"HttpOptions\(timeout=\d", line):
                    offenders.append(f"{p.relative_to(ROOT)}:{n}")
    assert not offenders, offenders