"""scripts/replay_missing.py: reading a replay's output."""
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def script():
    path = Path(__file__).resolve().parent.parent / "scripts" / "replay_missing.py"
    spec = importlib.util.spec_from_file_location("replay_missing_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_added_and_skipped_counts_are_read_from_the_log(script):
    assert script.added_and_skipped("... \u2713 Added 10 new cards, skipped 20 duplicates.\n") == (10, 20)
    assert script.added_and_skipped("Added 1 new card, skipped 1 duplicate") == (1, 1)
    assert script.added_and_skipped("nothing here") is None


@pytest.mark.parametrize("text,expected", [
    ("429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel-FreeTier", True),
    ("Error 429: quota", True),
    ("503 UNAVAILABLE high demand", False),
    ("Items extracted: 28", False),
])
def test_quota_exhaustion_is_recognised_and_an_overload_is_not(script, text, expected):
    assert script.quota_exhausted(text) is expected
