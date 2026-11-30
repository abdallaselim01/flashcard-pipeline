"""Static guard: a name that is used but never defined/imported (or imported only inside a function that uses it
before the import runs) is a bug that unit tests with mocks do not see -- it surfaced only in a live run."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_no_undefined_names_in_src_or_scripts():
    pytest.importorskip("pyflakes")
    out = subprocess.run([sys.executable, "-B", "-m", "pyflakes", "src", "scripts"], cwd=ROOT,
                         capture_output=True, text=True).stdout
    bad = [l for l in out.splitlines() if "undefined name" in l or "referenced before assignment" in l
           or "defined in enclosing scope" in l]
    assert not bad, "\n".join(bad)