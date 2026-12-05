"""The extraction snapshot, and the pipeline's refusal to wait for a daily quota that waiting cannot bring back."""
from unittest.mock import patch

import pytest

from flashcards import extraction_snapshot as snap
from flashcards.extractor import VocabItem
from flashcards.pipeline import _with_outer_retry


def test_a_snapshot_round_trips_and_a_missing_one_is_none():
    assert snap.load_snapshot("example_course", "vid1") is None
    items = [VocabItem(term="tea", meaning="شاي", category="vocabulary")]
    path = snap.save_snapshot("example_course", "vid1", "Lesson 1", items)
    assert path.exists()
    loaded = snap.load_snapshot("example_course", "vid1")
    assert loaded["title"] == "Lesson 1" and loaded["items"][0]["term"] == "tea" and loaded["items"][0]["meaning"] == "شاي"


def test_saving_again_replaces_the_previous_snapshot_of_the_lesson():
    snap.save_snapshot("c", "v", "t", [{"term": "a", "meaning": "x"}])
    snap.save_snapshot("c", "v", "t", [{"term": "b", "meaning": "y"}, {"term": "c", "meaning": "z"}])
    assert [i["term"] for i in snap.load_snapshot("c", "v")["items"]] == ["b", "c"]


def test_a_snapshot_with_a_windows_bom_still_loads():
    path = snap.snapshot_path("c", "v")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'\xef\xbb\xbf{"video_id": "v", "title": "t", "items": []}')
    assert snap.load_snapshot("c", "v")["video_id"] == "v"


def test_a_spent_daily_quota_is_not_waited_for():
    calls = []

    def fn():
        calls.append(1)
        raise RuntimeError("All models in fallback chain failed. Last error: 429 RESOURCE_EXHAUSTED "
                           "GenerateRequestsPerDayPerProjectPerModel-FreeTier")

    lines = []
    with patch("flashcards.pipeline.time.sleep") as fake_sleep, \
            patch("flashcards.pipeline.has_open_key", return_value=False):   # no other key to switch to, whatever .env holds
        with pytest.raises(RuntimeError, match="GenerateRequestsPerDay"):
            _with_outer_retry(fn, "All models were unavailable", lines.append)
    assert len(calls) == 1
    fake_sleep.assert_not_called()
    assert any("daily Gemini quota" in ln for ln in lines)


def test_an_ordinary_outage_is_still_waited_out():
    calls = []

    def fn():
        calls.append(1)
        if len(calls) < 2:
            raise RuntimeError("503 UNAVAILABLE high demand")
        return "ok"

    with patch("flashcards.pipeline.time.sleep") as fake_sleep:
        assert _with_outer_retry(fn, "x", lambda m: None) == "ok"
    assert len(calls) == 2 and fake_sleep.call_count == 1
