from flashcards import monitor


def test_longest_wait_is_counted_per_stage(monkeypatch):
    rows = [{"kind": "ok", "step": 0, "sec": 90}, {"kind": "ok", "step": 1, "sec": 300}, {"kind": "ok", "sec": 900}]
    monkeypatch.setattr(monitor, "_status_rows", lambda: rows)
    assert monitor._longest_seen(1) == 300
    assert monitor._longest_seen(3) is None


def test_a_stopped_run_breaks_a_row_of_faults():
    assert monitor._repeat({"runs": [{"kind": "other"}, {"kind": "stopped"}]}) is None


def test_the_attempt_log_holds_only_this_stay_in_the_pipeline():
    runs = [{"video": "v", "start": t, "mtime": t, "seconds": 1.0, "finished": True, "kind": "ok", "attempts": []} for t in (1000, 90000)]
    assert len(monitor._history("v", runs, False, since_ts=90000)["runs"]) == 1


def test_a_lesson_keeps_its_place_through_a_failure_until_it_finishes(tmp_path, monkeypatch):
    from flashcards import stays
    monkeypatch.setattr(stays, "STAYS_DIR", tmp_path)
    stays.enter("c", "v", "u", now=100)
    stays.failed("c", "v", "503", now=200)
    stays.enter("c", "v", "u", now=300)
    assert stays.load("c", "v")["since"] == 100 and stays.load("c", "v")["failures"] == 1
    stays.leave("c", "v")
    assert stays.load("c", "v") is None
