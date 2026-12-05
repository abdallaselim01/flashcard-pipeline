"""The listener only serves this machine's own pages: a request from any other website must not queue a lesson, spend the model quota
or mark a review done (listener.check_request), and what it does answer carries a CORS header for that one origin, not for *."""
import http.client
import threading
from http.server import ThreadingHTTPServer

import pytest

from flashcards import listener

YT = "https://www.youtube.com"
HOST = {"Host": "127.0.0.1:8934"}


@pytest.mark.parametrize("path,headers", [
    ("/process", {**HOST, "Origin": YT}),                         # the bookmarklet
    ("/process", {**HOST, "Origin": "https://m.youtube.com"}),
    ("/process", {**HOST}),                                       # a local tool: no browser headers at all
    ("/process", {**HOST, "Sec-Fetch-Site": "none"}),             # typed in the address bar
    ("/correct", {"Host": "localhost:8934", "Origin": "null"}),   # a review sheet opened from disk
    ("/reviewed", {**HOST, "Origin": "null"}),
])
def test_allowed(path, headers):
    assert listener.check_request(path, headers) is None


@pytest.mark.parametrize("path,headers", [
    ("/process", {**HOST, "Origin": "https://evil.example"}),
    ("/process", {**HOST, "Origin": "null"}),                     # "null" may correct/mark a review, never start a lesson
    ("/process", {**HOST, "Origin": "https://www.youtube.com.evil.example"}),
    ("/process", {**HOST, "Sec-Fetch-Site": "cross-site"}),       # e.g. <img src=".../process?url=..."> from another page
    ("/correct", {**HOST, "Origin": "https://evil.example"}),
    ("/process", {"Host": "rebind.evil.example:8934", "Origin": YT}),   # DNS rebinding
    ("/process", {}),                                             # no Host header
])
def test_refused(path, headers):
    assert listener.check_request(path, headers) is not None


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), listener.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def _request(port, method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp, data


def test_foreign_origin_gets_403_and_no_cors_header(server):
    resp, _ = _request(server, "GET", "/process?url=https://youtu.be/x", {"Origin": "https://evil.example"})
    assert resp.status == 403
    assert resp.getheader("Access-Control-Allow-Origin") is None


def test_allowed_origin_is_echoed_not_wildcarded(server):
    resp, _ = _request(server, "GET", "/nothing-here", {"Origin": YT})   # an unknown path: 404, so no lesson is queued
    assert resp.status == 404
    assert resp.getheader("Access-Control-Allow-Origin") == YT
    assert resp.getheader("Vary") == "Origin"


def test_preflight_from_a_foreign_origin_is_refused(server):
    resp, _ = _request(server, "OPTIONS", "/process", {"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert resp.status == 403


def test_oversized_body_is_refused(server):
    resp, _ = _request(server, "POST", "/correct", {"Content-Length": str(listener.MAX_BODY_BYTES + 1), "Content-Type": "application/json"}, body=b"{}")
    assert resp.status == 413
