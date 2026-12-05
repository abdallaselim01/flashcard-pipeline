"""flashcards.retention: what the weekly job recycles, and, as important, what it never touches."""
import os
import time
from pathlib import Path

from flashcards import retention

DAY = 86400
NOW = 1_800_000_000.0


def _make(path: Path, age_days: float, is_dir=True):
    if is_dir:
        path.mkdir(parents=True)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x", encoding="utf-8")
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


def _doomed(root):
    return sorted(str(p.relative_to(root)).replace("\\", "/") for _, p in retention.plan(root, NOW))


def test_weekly_backups_keep_the_newest_eight(tmp_path):
    for i in range(11):
        _make(tmp_path / "backups" / f"2026{i + 1:02d}01_100000_scheduled_weekly", age_days=300 - i * 7)
    doomed = _doomed(tmp_path)
    assert len(doomed) == 3
    assert doomed == [f"backups/2026{i + 1:02d}01_100000_scheduled_weekly" for i in range(3)]


def test_code_snapshots_keep_three(tmp_path):
    for i in range(5):
        _make(tmp_path / "backups" / f"code_before_x{i}", age_days=50 - i)
    assert len(_doomed(tmp_path)) == 2


def test_operation_backups_need_to_be_both_beyond_ten_and_older_than_sixty_days(tmp_path):
    for i in range(12):   # 12 young ones: beyond the newest 10 but not old enough
        _make(tmp_path / "backups" / f"20261101_1000{i:02d}_audit_cards", age_days=5 + i)
    assert _doomed(tmp_path) == []
    _make(tmp_path / "backups" / "20260101_100000_pre_wipe", age_days=200)
    assert _doomed(tmp_path) == ["backups/20260101_100000_pre_wipe"]


def test_unstamped_and_foreign_entries_are_never_touched(tmp_path):
    _make(tmp_path / "backups" / "notes", age_days=900)
    _make(tmp_path / "backups" / "anki_before_x.json", age_days=900, is_dir=False)
    _make(tmp_path / "backups" / "prompt_variants", age_days=900)
    _make(tmp_path / "logs" / "tasks" / "update_ytdlp.log", age_days=900, is_dir=False)   # self-rotating, outside the rules
    assert _doomed(tmp_path) == []


def test_run_logs_keep_forty_and_anything_younger_than_a_month(tmp_path):
    for i in range(45):
        _make(tmp_path / "logs" / "example_course" / f"run{i:02d}_audit", age_days=100 + i)
    for i in range(5):
        _make(tmp_path / "logs" / "example_course" / f"fresh{i}_audit", age_days=i)
    doomed = _doomed(tmp_path)
    assert len(doomed) == 10 and all("run" in d for d in doomed)   # 50 entries, 40 kept: the 10 oldest go, all well past 30 days


def test_audit_reports_keep_ten_and_thirty_days(tmp_path):
    for i in range(14):
        _make(tmp_path / "data" / "audit_cards" / f"audit_{i}.json", age_days=40 + i, is_dir=False)
    assert len(_doomed(tmp_path)) == 4


def test_prune_sends_exactly_the_plan_to_the_recycler(tmp_path, monkeypatch):
    for i in range(10):
        _make(tmp_path / "backups" / f"2026{i + 1:02d}01_100000_scheduled_weekly", age_days=300 - i * 7)
    seen = []
    monkeypatch.setattr(time, "time", lambda: NOW)
    n = retention.prune(tmp_path, recycler=seen.append, log=lambda *_: None)
    assert n == 2 == len(seen)
    assert all(p.exists() for p in seen)   # the injected recycler removed nothing: prune itself never deletes


def _cache_entry(path: Path, model, age_days):
    import json
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"text": "x"} if model is None else {"text": "x", "model": model}
    path.write_text(json.dumps(body), encoding="utf-8")
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


def test_ai_cache_answers_of_models_outside_the_chain_go_after_two_weeks_and_the_rest_stay(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")      # the chain as the tests fix it
    cache = tmp_path / "data" / "ai_cache"
    _cache_entry(cache / "a.json", "gemini-3.8-flash", age_days=90)               # served by the gateway: stays however old
    _cache_entry(cache / "b.json", "gemini-3.6-flash", age_days=90)
    _cache_entry(cache / "c.json", "gemini-4-mystery", age_days=90)               # its model is not in the chain: obsolete
    _cache_entry(cache / "d.json", None, age_days=90)                             # no model recorded (oldest entries): never served
    _cache_entry(cache / "e.json", "gemini-4-mystery", age_days=3)                # obsolete but recent: grace period
    (cache / "f.json").write_text("not json", encoding="utf-8")                  # unreadable: never servable
    os.utime(cache / "f.json", (NOW - 90 * DAY, NOW - 90 * DAY))
    assert _doomed(tmp_path) == ["data/ai_cache/c.json", "data/ai_cache/d.json", "data/ai_cache/f.json"]


def test_a_model_added_to_the_chain_makes_its_stored_answers_count_again(tmp_path, monkeypatch):
    cache = tmp_path / "data" / "ai_cache"
    _cache_entry(cache / "c.json", "gemini-4-mystery", age_days=90)
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash")
    assert _doomed(tmp_path) == ["data/ai_cache/c.json"]
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-4-mystery")
    assert _doomed(tmp_path) == []
