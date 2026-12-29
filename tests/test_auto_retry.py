import time

from flashcards import health, listener, models, stays

URL = "https://www.youtube.com/watch?v=abcdefghijk"
KEY = ("example_course", "abcdefghijk")


def _failed(error="503 UNAVAILABLE", sent=True):
    stays.enter(*KEY, URL)
    stays.failed(*KEY, error, sent=sent)


def _retry(monkeypatch, later, wait=0):
    monkeypatch.setattr(models, "seconds_until_open", lambda chain: wait)
    queued = []
    listener._retry_failed_lessons(time.time() + later, lambda url, course: (queued.append(url), ("queued", 1))[1])
    return queued


def test_a_failed_lesson_is_retried_after_its_pause_only(monkeypatch):
    _failed()
    assert _retry(monkeypatch, 10) == []
    assert _retry(monkeypatch, 400) == [URL]
    assert stays.load(*KEY)["retries"] == 1


def test_a_closed_quota_waits_and_a_run_that_sent_nothing_is_not_counted(monkeypatch):
    _failed("getaddrinfo failed", sent=False)
    assert _retry(monkeypatch, 400, wait=100) == []
    assert _retry(monkeypatch, 400) == [URL]
    assert stays.load(*KEY)["retries"] == 0


def test_it_gives_up_after_the_limit_and_a_manual_run_starts_over(monkeypatch):
    _failed()
    for _ in range(36):
        stays.note_retry(*KEY, count=True)
    monkeypatch.setattr(listener, "send_toast", lambda *a, **k: None)
    assert _retry(monkeypatch, 99999) == []
    assert stays.load(*KEY)["gave_up"]
    stays.enter(*KEY, URL)
    assert stays.load(*KEY)["retries"] == 0


def test_a_problem_is_told_once_and_forgotten_when_fixed():
    told, issue = [], [("disk_low", "x", 0)]
    state = health.apply_policy({}, issue, 1000.0, told.append)
    health.apply_policy(state, issue, 2000.0, told.append)
    assert told == ["x"]
    assert health.apply_policy(state, [], 3000.0, told.append)["issues"] == {}


def test_models_down_and_a_damaged_database_are_found(tmp_path, monkeypatch):
    from flashcards import archive, dashboard
    log = tmp_path / "calls.jsonl"
    monkeypatch.setattr(dashboard, "LOG", log)
    log.write_text('{"kind": "ok"}\n{"kind": "busy"}\n{"kind": "quota"}\n{"kind": "busy"}\n', encoding="utf-8")
    assert health.check_models()[0][0] == "models_down"
    log.write_text('{"kind": "busy"}\n{"kind": "ok"}\n', encoding="utf-8")
    assert health.check_models() == []
    archive.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    archive.DB_PATH.write_bytes(b"not a database" * 100)
    assert health.check_database()[0][0] == "db_integrity"
