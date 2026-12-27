"""The read-only /status web page of the listener: the same picture as `cli status`, as HTML, over real HTTP on a throwaway port."""
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import pytest

from flashcards import listener, status
from flashcards.courses import DEFAULT_COURSE_ID, get_course


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), listener.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def get(srv, path):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_address[1]}{path}", timeout=10) as r:
            return r.status, r.headers.get("Content-Type"), r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), e.read().decode("utf-8")


def test_the_page_reads_live_data_and_escapes_it():
    html = status.page(get_course(DEFAULT_COURSE_ID))
    assert html.startswith("<!doctype html>") and "/status/data" in html and "/status/stream" in html and "innerHTML" not in html


def test_the_text_is_what_the_terminal_command_prints():
    course = get_course(DEFAULT_COURSE_ID)
    with patch.object(status, "text", return_value="THE PICTURE"):
        printed = []
        assert status.show(course, log=printed.append) == 0
    assert printed == ["THE PICTURE"]


def test_status_and_its_data_are_served(server):
    code, ctype, _ = get(server, "/status")
    assert code == 200 and ctype.startswith("text/html")
    with patch("flashcards.dashboard.data", return_value={"step": None}) as data:
        code, ctype, body = get(server, "/status/data")
    assert code == 200 and ctype.startswith("application/json") and '"step": null' in body
    assert data.call_args.args[0].id == DEFAULT_COURSE_ID


def test_an_unknown_course_is_a_404_not_a_crash(server):
    code, _, body = get(server, "/status?course=no-such-course")
    assert code == 404 and "no-such-course" in body


def test_the_status_page_still_refuses_a_foreign_host(server):
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/status", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=10)
    assert err.value.code == 403

def test_history_and_warnings_come_from_the_run_logs(tmp_path, monkeypatch):
    from flashcards import monitor
    folder = tmp_path / "c"
    (folder / "20260101_100000_audit").mkdir(parents=True)
    (folder / "20260101_100000.log").write_text(
        "course=c url=https://www.youtube.com/watch?v=abcdefghijk\n[+   1.0s]   \u26a0 Sync did not complete.\n"
        "=== run finished: ok (added 1, skipped 0) (total 5.0s) ===\n", encoding="utf-8")
    (folder / "20260101_100000_audit" / "events.jsonl").write_text(
        '{"t": 1, "event": "attempt_end", "ok": false, "error": "503 UNAVAILABLE"}\n{"t": 2, "event": "attempt_end", "ok": true}\n', encoding="utf-8")
    monkeypatch.setattr(monitor, "LOGS_DIR", tmp_path)
    runs = monitor._runs("c")
    history = monitor._history("abcdefghijk", runs, False)
    assert history["attempt_counts"] == {"busy": 1, "ok": 1}
    assert monitor.explain_warning(runs[0]["warnings"][0])["level"] == "attention"
