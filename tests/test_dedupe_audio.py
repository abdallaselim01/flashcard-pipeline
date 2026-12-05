"""One video's audio is stored ONCE: the surplus copy goes, the last copy never does, and no course makes a second one."""
import importlib.util
from pathlib import Path

import pytest

from flashcards import archive, lesson_audio
from flashcards.courses import get_course


@pytest.fixture(scope="module")
def dedupe():
    path = Path(__file__).resolve().parent.parent / "scripts" / "dedupe_audio.py"
    spec = importlib.util.spec_from_file_location("dedupe_audio_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _copy(course, sha="aaa", referenced=False):
    return {"path": f"C:/x/{course}/v.mp3", "course": course, "sha": sha, "referenced": referenced}


# ---- the plan -------------------------------------------------------------------------------------------
def test_the_copy_an_archive_row_points_at_stays_and_the_orphan_goes(dedupe):
    plan = dedupe.plan_duplicates({"v": [_copy("example_course"), _copy("example_audio", referenced=True)]})
    assert plan[0]["keep"].endswith("example_audio/v.mp3")
    assert plan[0]["recycle"] == ["C:/x/example_course/v.mp3"] and plan[0]["skip"] is None


def test_when_no_copy_is_pointed_at_exactly_one_still_stays(dedupe):
    plan = dedupe.plan_duplicates({"v": [_copy("b"), _copy("a"), _copy("c")]})[0]
    assert plan["keep"].endswith("/a/v.mp3") and len(plan["recycle"]) == 2 and plan["keep"] not in plan["recycle"]


def test_a_lessons_only_copy_is_never_listed(dedupe):
    assert dedupe.plan_duplicates({"v": [_copy("example_course")]}) == []


def test_copies_that_differ_or_are_both_in_use_are_not_touched(dedupe):
    differ = dedupe.plan_duplicates({"v": [_copy("a", sha="1"), _copy("b", sha="2")]})[0]
    assert differ["recycle"] == [] and "differ" in differ["skip"]
    both_used = dedupe.plan_duplicates({"v": [_copy("a", referenced=True), _copy("b", referenced=True)]})[0]
    assert both_used["recycle"] == [] and "repoint" in both_used["skip"]


# ---- no course makes a second copy ----------------------------------------------------------------------------
@pytest.fixture
def archive_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "AUDIO_ARCHIVE_DIR", tmp_path / "audio_archive")
    return archive.AUDIO_ARCHIVE_DIR


def _store(archive_dir, course, vid, data=b"mp3-bytes"):
    p = archive_dir / course / f"{vid}.mp3"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    p.with_suffix(".json").write_text('{"title": "T", "duration": 60, "upload_ts": 1, "url": "u"}', encoding="utf-8")
    return p


def test_find_archived_audio_prefers_the_courses_own_copy_then_any_other(archive_dir):
    other = _store(archive_dir, "example_course", "vidAAAAAAAA")
    assert lesson_audio.find_archived_audio("vidAAAAAAAA", "example_audio") == other        # another course's: reused
    own = _store(archive_dir, "example_audio", "vidAAAAAAAA")
    assert lesson_audio.find_archived_audio("vidAAAAAAAA", "example_audio") == own          # its own first
    assert lesson_audio.find_archived_audio("nope", "example_audio") is None


def test_an_empty_file_is_not_an_archived_audio(archive_dir):
    _store(archive_dir, "example_course", "vidEEEEEEEE", data=b"")
    assert lesson_audio.find_archived_audio("vidEEEEEEEE", "example_audio") is None


def test_a_course_reuses_another_courses_audio_instead_of_storing_it_again(archive_dir, monkeypatch):
    stored = _store(archive_dir, "example_course", "abcdefghijk")
    monkeypatch.setattr(lesson_audio, "fetch_audio", lambda *a, **k: pytest.fail("downloaded a video that is already archived"))
    path, meta = lesson_audio.ensure_audio(get_course("example_audio"), "https://www.youtube.com/watch?v=abcdefghijk", log=lambda m: None)
    assert path == stored and meta["title"] == "T"
    assert not (archive_dir / "example_audio" / "abcdefghijk.mp3").exists()                 # no second copy was made
