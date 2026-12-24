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


def test_the_page_is_the_status_text_escaped_inside_html_that_reloads_itself():
    with patch.object(status, "text", return_value="Course x <b>&</b>\n  Listener: answers"):
        html = status.page(get_course(DEFAULT_COURSE_ID))
    assert "Course x &lt;b&gt;&amp;&lt;/b&gt;" in html and "<b>" not in html
    assert 'http-equiv="refresh" content="30"' in html and html.startswith("<!doctype html>")


def test_the_text_is_what_the_terminal_command_prints():
    course = get_course(DEFAULT_COURSE_ID)
    with patch.object(status, "text", return_value="THE PICTURE"):
        printed = []
        assert status.show(course, log=printed.append) == 0
    assert printed == ["THE PICTURE"]


def test_status_is_served_as_html_and_asks_for_the_requested_course(server):
    with patch.object(status, "text", return_value="Course picture") as text:
        code, ctype, body = get(server, "/status")
    assert code == 200 and ctype.startswith("text/html") and "Course picture" in body
    assert text.call_args.args[0].id == DEFAULT_COURSE_ID


def test_an_unknown_course_is_a_404_not_a_crash(server):
    code, _, body = get(server, "/status?course=no-such-course")
    assert code == 404 and "no-such-course" in body


def test_the_status_page_still_refuses_a_foreign_host(server):
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/status", headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=10)
    assert err.value.code == 403