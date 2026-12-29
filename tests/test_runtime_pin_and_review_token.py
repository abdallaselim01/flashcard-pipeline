from flashcards import listener, review_state, review_token, runtime


def _python(root, name):
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "python.exe").write_bytes(b"")
    return folder


def test_only_a_newer_stable_patch_of_the_same_line_is_picked_and_the_pin_can_be_put_back(tmp_path):
    old = _python(tmp_path, "cpython-3.15.2-windows-x86_64-none")
    new = _python(tmp_path, "cpython-3.15.3-windows-x86_64-none")
    _python(tmp_path, "cpython-3.15.4rc1-windows-x86_64-none")
    _python(tmp_path, "cpython-3.16.0-windows-x86_64-none")
    venv = tmp_path / "venv"
    venv.mkdir()
    cfg = f"home = {old}\nversion = 3.15.2\nexecutable = {old / 'python.exe'}\n"
    runtime.write_cfg(venv, cfg)
    assert runtime.newer_patch(venv) == new
    previous = runtime.pin(venv, new)
    assert runtime.home_of(runtime.read_cfg(venv)) == new and "version = 3.15.3" in runtime.read_cfg(venv)
    assert runtime.newer_patch(venv) is None
    runtime.write_cfg(venv, previous)
    assert runtime.read_cfg(venv) == cfg


def test_the_token_is_made_once_and_kept(tmp_path):
    first = review_token.token(tmp_path)
    assert len(first) >= 24 and review_token.token(tmp_path) == first


def test_a_null_origin_without_the_token_is_refused(tmp_path, monkeypatch):
    import http.client
    import json
    import threading
    from http.server import ThreadingHTTPServer

    monkeypatch.setattr(review_state, "DEFAULT_ROOT", tmp_path)
    marked = []
    monkeypatch.setattr(review_state, "mark_reviewed", lambda *a: marked.append(a))
    server = ThreadingHTTPServer(("127.0.0.1", 0), listener.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(headers):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        connection.request("POST", "/reviewed", json.dumps({"cycle_no": 1}), {"Origin": "null", **headers})
        status = connection.getresponse().status
        connection.close()
        return status

    try:
        assert post({}) == 403 and post({"X-Review-Token": "wrong"}) == 403 and not marked
        assert post({"X-Review-Token": review_token.token(tmp_path)}) == 200 and len(marked) == 1
    finally:
        server.shutdown()
        server.server_close()
