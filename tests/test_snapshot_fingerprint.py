"""fingerprint.py / extraction_snapshot.py: a snapshot knows whether it was made under today's prompts and settings."""
from types import SimpleNamespace
from unittest.mock import patch

from flashcards import archive, fingerprint, gateway, pipeline
from flashcards import extraction_snapshot as es

LONG = "x" * 500


def _fp(src_dir, signature="s1"):
    fingerprint.prompt_fingerprint.cache_clear()
    with patch.object(fingerprint, "_SRC", src_dir), patch.object(gateway, "settings_signature", lambda: signature):
        return fingerprint.prompt_fingerprint()


def test_a_long_string_counts_but_a_docstring_and_a_short_constant_do_not(tmp_path):
    module = tmp_path / "m.py"
    module.write_text(f'"""{LONG}"""\nSHORT = "hello"\nPROMPT = "{LONG}"\n', encoding="utf-8")
    base = _fp(tmp_path)
    module.write_text(f'"""{LONG}y"""\nSHORT = "bye"\nPROMPT = "{LONG}"\n', encoding="utf-8")
    assert _fp(tmp_path) == base                                     # nothing the AI is asked changed
    module.write_text(f'"""d"""\nPROMPT = "{LONG}z"\n', encoding="utf-8")
    assert _fp(tmp_path) != base


def test_the_api_settings_are_part_of_it(tmp_path):
    (tmp_path / "m.py").write_text(f'PROMPT = "{LONG}"\n', encoding="utf-8")
    assert _fp(tmp_path, "s1") != _fp(tmp_path, "s2")


def test_a_snapshot_is_current_only_under_the_prompts_it_was_made_with(tmp_path):
    with patch.object(es, "SNAPSHOT_DIR", tmp_path):
        with patch.object(es, "prompt_fingerprint", lambda: "aaa"):
            es.save_snapshot("c", "v1", "t", [{"term": "x"}])
            assert es.is_current(es.load_snapshot("c", "v1"))
        with patch.object(es, "prompt_fingerprint", lambda: "bbb"):
            assert not es.is_current(es.load_snapshot("c", "v1"))
            assert not es.is_current({"video_id": "v0", "items": []})   # made before fingerprints existed


def test_refresh_stops_at_the_first_failure_and_reports_what_is_still_stale(tmp_path):
    lessons = [SimpleNamespace(video_id=v) for v in ("v1", "v2", "v3")]
    calls = []

    def fake_replay(vid, course_id, log=None, snapshot_only=False):
        calls.append(vid)
        if vid == "v2":
            return SimpleNamespace(ok=False)
        with patch.object(es, "prompt_fingerprint", lambda: "new"):
            es.save_snapshot(course_id, vid, "t", [])
        return SimpleNamespace(ok=True)

    with patch.object(es, "SNAPSHOT_DIR", tmp_path):
        with patch.object(es, "prompt_fingerprint", lambda: "old"):
            for lesson in lessons:
                es.save_snapshot("c", lesson.video_id, "t", [])
        with patch.object(es, "prompt_fingerprint", lambda: "new"), patch.object(archive, "ordered_lessons", return_value=lessons), \
                patch.object(pipeline, "replay_lesson", fake_replay):
            left = pipeline.refresh_stale_snapshots("c", log=lambda *_: None)
    assert calls == ["v1", "v2"] and left == ["v2", "v3"]
