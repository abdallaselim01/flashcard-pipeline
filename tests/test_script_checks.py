"""The standalone check scripts (tests/check_*.py: plain scripts that print FAIL lines and exit non-zero) run as part of the suite, each
in its own process, so `python -m pytest tests` is the one command that runs every check. They are named check_*.py, not test_*.py,
because pytest would import a test_*.py script at collection and its module-level code (a sys.exit, a listener server) would take
the whole run down with it. tests/check_formatting.py is not in this list: it reads the live deck."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
SCRIPTS = ["card_ops", "coherence", "completion", "roots_fix", "summary_v2", "trace_logging"]


def test_every_check_script_is_listed():
    on_disk = {p.stem[len("check_"):] for p in TESTS.glob("check_*.py")} - {"formatting"}
    assert on_disk == set(SCRIPTS)


@pytest.mark.parametrize("name", SCRIPTS)
def test_check_script_passes(name):
    env = {**os.environ, "FLASHCARDS_AI_CACHE": "0", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, "-B", str(TESTS / f"check_{name}.py")], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=180, env=env)
    failures = [line for line in (proc.stdout or "").splitlines() if line.startswith("FAIL")]
    assert proc.returncode == 0 and not failures, "\n".join(failures[:10]) + (proc.stderr or "")[-600:]
