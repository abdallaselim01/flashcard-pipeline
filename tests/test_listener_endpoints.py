"""The listener's POST endpoints used by the review page, exercised over real HTTP on a throwaway port."""
import json
import socket
import threading
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from flashcards import listener, review_state


@pytest.fixture()
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), listener.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _body(resp):
    raw = resp.read().decode("utf-8")
    try:
        return json.loads(raw)
    except ValueError:
        return raw  # e.g. the plain-text 404


def post(srv, path, body):
    req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}{path}",
                                 data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, _body(r)
    except urllib.error.HTTPError as e:
        return e.code, _body(e)


def test_correct_with_a_pattern_returns_the_pattern_verdict(server):
    seen = {}

    def fake_pattern(course, pattern, text, log=print):
        seen.update(pattern=pattern, text=text)
        return SimpleNamespace(corrected_text="By the time I came, he had left.", followed_pattern=True, feedback="عاش")

    pattern = {"rule": "Past Perfect Tense", "title": "ordering past events", "explanation": "x", "examples": ["e"]}
    with patch.object(listener, "get_course", return_value=SimpleNamespace(id="c")), \
         patch.object(listener, "correct_pattern_writing", fake_pattern):
        status, data = post(server, "/correct", {"text": "By the time I came, he had left.", "pattern": pattern, "course_id": "example_course"})
    assert status == 200
    assert data == {"corrected_text": "By the time I came, he had left.", "followed_pattern": True, "feedback": "عاش"}
    assert seen["pattern"] == pattern and seen["text"] == "By the time I came, he had left."


def test_correct_without_a_pattern_still_checks_the_target_words(server):
    fake = lambda course, words, text, log=print: SimpleNamespace(  # noqa: E731
        corrected_text=text, used_words=words, missing_words=[], feedback="")
    with patch.object(listener, "get_course", return_value=SimpleNamespace(id="c")), patch.object(listener, "correct_writing", fake):
        status, data = post(server, "/correct", {"text": "I bought a mop.", "words": ["mop"]})
    assert status == 200 and data["used_words"] == ["mop"] and "followed_pattern" not in data


def test_correct_rejects_an_empty_text(server):
    assert post(server, "/correct", {"text": "  ", "pattern": {"rule": "r"}})[0] == 400


def test_reviewed_records_the_cycle_and_stops_its_reminders(server, tmp_path):
    review_state.mark_generated(tmp_path, "example_course", 3, datetime(2026, 10, 1, 20, 0))
    with patch.object(review_state, "DEFAULT_ROOT", tmp_path):
        status, data = post(server, "/reviewed", {"course_id": "example_course", "cycle_no": 3})
    assert (status, data) == (200, {"ok": True})
    assert review_state.load(tmp_path, "example_course")["cycles"]["3"]["reviewed_at"]
    assert review_state.due_reminder(tmp_path, "example_course", datetime(2026, 10, 3, 9, 0)) is None


def test_reviewed_rejects_a_bad_cycle_number(server, tmp_path):
    with patch.object(review_state, "DEFAULT_ROOT", tmp_path):
        assert post(server, "/reviewed", {"course_id": "example_course", "cycle_no": "three"})[0] == 400
    assert review_state.load(tmp_path, "example_course") == {"cycles": {}}


def test_unknown_post_paths_are_404(server):
    assert post(server, "/nope", {})[0] == 404


def test_a_refused_post_is_answered_only_after_its_body_was_read(server):
    # an answer sent while body bytes are still unread makes Windows reset the connection, and the client loses the answer
    port = server.server_address[1]
    with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
        s.sendall(f"POST /nope HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 10\r\n\r\n".encode())
        s.settimeout(0.5)
        with pytest.raises(socket.timeout):
            s.recv(100)  # nothing yet: the server is still waiting for the body
        s.settimeout(10)
        s.sendall(b"0123456789")
        assert s.recv(100).split()[1] in (b"404", b"403")
