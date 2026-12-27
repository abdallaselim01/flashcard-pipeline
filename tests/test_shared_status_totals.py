"""Status page totals with shared keys: calls that never reached Google are not counted, and an unreadable record of the other project
is reported as partial instead of being shown as the whole."""
import json
import os
import time
import types
from datetime import datetime, timezone

import pytest

from flashcards import dashboard, gateway, models, monitor

MODEL = "gemini-3.8-flash"


class ConnectError(Exception):
    pass


@pytest.fixture
def calls_log(tmp_path, monkeypatch):
    path = tmp_path / "status_calls.jsonl"
    monkeypatch.setattr(dashboard, "LOG", path)
    return path


def _used():
    course = types.SimpleNamespace(gemini_models=None)
    return monitor._quota(course, {"reset": time.time() + 3600})


def _call_failing_with(error):
    def generate(**_):
        raise error

    with pytest.raises(type(error)):
        gateway.generate_until_complete(generate, model=MODEL, contents="text")


@pytest.mark.parametrize("error", [ConnectError("refused"), OSError("[Errno 11001] getaddrinfo failed")])
def test_a_call_that_never_reached_google_is_logged_as_net_and_not_counted(calls_log, error):
    _call_failing_with(error)
    assert [json.loads(line)["kind"] for line in calls_log.read_text(encoding="utf-8").splitlines()] == ["net"]
    assert _used()["used"] == 0


def test_a_call_google_answered_with_an_error_is_counted(calls_log):
    _call_failing_with(RuntimeError("503 UNAVAILABLE"))
    assert _used()["used"] == 1


def _owner(tmp_path, monkeypatch):
    """The project that owns the shared keys file, with an empty data folder."""
    root = tmp_path / "owner"
    (root / "data").mkdir(parents=True)
    (root / ".env").write_text(f"GEMINI_API_KEY={os.environ['GEMINI_API_KEY']}\n", encoding="utf-8")
    monkeypatch.setenv("GEMINI_KEYS_FILE", str(root / ".env"))
    return root


def test_without_a_shared_file_the_totals_are_not_partial(calls_log):
    assert _used()["partial"] is False


def test_nothing_written_yet_by_the_other_project_is_not_partial(calls_log, tmp_path, monkeypatch):
    _owner(tmp_path, monkeypatch)
    assert _used()["partial"] is False


def test_readable_records_of_the_other_project_are_added_and_not_partial(calls_log, tmp_path, monkeypatch):
    root = _owner(tmp_path, monkeypatch)
    day = datetime.fromtimestamp(time.time() + 3600 - 43200, timezone.utc).date().isoformat()
    (root / "data" / "gemini_usage_state.json").write_text(json.dumps({"day": day, "counts": {MODEL: 3}}), encoding="utf-8")
    quota = _used()
    assert (quota["used"], quota["partial"]) == (3, False)


@pytest.mark.parametrize("name", ["gemini_usage_state.json", "gemini_exhausted_state.json"])
def test_a_damaged_record_of_the_other_project_is_partial(calls_log, tmp_path, monkeypatch, name):
    root = _owner(tmp_path, monkeypatch)
    (root / "data" / name).write_text("{not json", encoding="utf-8")
    assert _used()["partial"] is True


def test_a_missing_shared_file_is_partial(calls_log, tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_KEYS_FILE", str(tmp_path / "gone" / ".env"))
    assert _used()["partial"] is True
