"""Test isolation: nothing a test runs may touch the project's real data, logs or backups, or reach a real server."""
import importlib

import pytest

# Every module-level path under data/, logs/ or backups/, once per module that holds it under its own name (pipeline keeps its own
# AUDIO_ARCHIVE_DIR, wipe imports BACKUPS_ROOT ...): redirecting it in one module leaves the others pointing at the real folder. The
# third item names the temp folder, so modules that share a real path share the redirected one. tests/check_coherence.py compares this
# list with the source: a path added there and missing here fails the suite, so no test can leave traces in the project again.
ISOLATED_PATHS = [
    ("anki", "BACKUPS_ROOT", "backups"),
    ("config", "TMP_DIR", "tmp"),
    ("disposal", "TMP_DIR", "tmp"),
    ("tts", "TMP_DIR", "tmp"),
    ("archive", "AUDIO_ARCHIVE_DIR", "audio_archive"),
    ("archive", "DB_PATH", "transcripts.db"),
    ("extraction_snapshot", "SNAPSHOT_DIR", "extractions"),
    ("gateway", "CACHE_DIR", "ai_cache"),
    ("incomplete", "INCOMPLETE_DIR", "incomplete"),
    ("stays", "STAYS_DIR", "stays"),
    ("health", "STATE_PATH", "health_state.json"),
    ("listener", "EVENTS_PATH", "listener_events.jsonl"),
    ("monitor", "LOGS_DIR", "logs"),
    ("meaning_repair", "SKIPPED_DIR", "skipped_unverified"),
    ("models", "COOLDOWN_FILE", "model_cooldowns.json"),
    ("pipeline", "AUDIO_ARCHIVE_DIR", "audio_archive"),
    ("pipeline", "LOGS_DIR", "logs"),
    ("review", "DEFAULT_ROOT", "reviews"),
    ("review", "REVIEWS_DIR", "reviews"),
    ("review_state", "DEFAULT_ROOT", "reviews"),
    ("runlock", "LOCK_PATH", ".run.lock"),
    ("task_dispatch", "STATE_PATH", "guard_state.json"),
    ("tasklog", "LOG_DIR", "tasks"),
    ("wipe", "BACKUPS_ROOT", "backups"),
    ("wipe", "SNAPSHOT_DIR", "extractions"),
]


@pytest.fixture(autouse=True)
def _isolated_paths(tmp_path, monkeypatch):
    """Each path above points into the test's own temp folder."""
    for module, name, folder in ISOLATED_PATHS:
        monkeypatch.setattr(importlib.import_module(f"flashcards.{module}"), name, tmp_path / "isolated" / folder)
    # The suite must not depend on who started it: a holder of the real run lock (the library updater, the health check) hands its
    # children FLASHCARDS_RUNLOCK_HELD, which would make the run-lock tests see a lock they never took.
    monkeypatch.delenv("FLASHCARDS_RUNLOCK_HELD", raising=False)


@pytest.fixture(autouse=True)
def _dispose_for_real(monkeypatch):
    """Test files are deleted outright: a test run must not fill the Recycle Bin. (Inherited by the check_*.py subprocesses.)"""
    monkeypatch.setenv("FLASHCARDS_DISPOSAL", "delete")


@pytest.fixture(autouse=True)
def _fake_gemini_keys(monkeypatch):
    """A test's result never depends on which real keys this machine has: a fixed fake primary key, no fallback. (A call that actually
    leaves the process is stopped by _no_real_network below.)"""
    monkeypatch.setenv("GEMINI_API_KEY", "test-primary-key")
    from flashcards.config import KEY_NAMES
    for name in (*KEY_NAMES[1:], "GEMINI_KEYS_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _fixed_model_chain(monkeypatch):
    """Two models, so the tests about falling from one model to the next do not depend on the production chain (models.DEFAULT_CHAIN).
    A test about the default itself deletes the variable."""
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash")


@pytest.fixture(autouse=True)
def _ai_cache_off(monkeypatch):
    """The gateway's answer cache is off unless a test turns it on."""
    monkeypatch.setenv("FLASHCARDS_AI_CACHE", "0")


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    """A test never reaches a real server. A model call or an AnkiConnect call coming out of a test means a stub is stale: it would spend
    the daily quota or touch the real deck. Local sockets stay open (the listener tests use them), except AnkiConnect's own port."""
    import socket
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex

    def _check(address):
        host, port = (address[0], address[1]) if isinstance(address, tuple) else (address, None)
        if host not in ("127.0.0.1", "localhost", "::1") or port == 8765:
            raise OSError(f"a test may not reach {address}: stub the call")

    monkeypatch.setattr(socket.socket, "connect", lambda self, address, *a, **k: (_check(address), real_connect(self, address, *a, **k))[1])
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address, *a, **k: (_check(address), real_connect_ex(self, address, *a, **k))[1])


# No test (nor a check script it starts, which inherits the environment) writes into the real data/status_calls.jsonl.
__import__("os").environ["FLASHCARDS_STATUS_LOG"] = __import__("os").path.join(__import__("tempfile").mkdtemp(), "status_calls.jsonl")


def pytest_sessionfinish(session, exitstatus):
    session.config._all_passed = exitstatus == 0


def pytest_unconfigure(config):
    """After a fully passing run nothing of the scratch folder is kept. Pytest removes a passed test's own folder while files in it
    can still be open (a log handler, a database) or read-only (git objects), which Windows refuses, so the rest goes here, once
    everything is closed. A failed run keeps its folders for debugging."""
    import gc
    import logging
    import os
    import shutil
    import stat
    from pathlib import Path

    if not getattr(config, "_all_passed", False) or not config.option.basetemp:
        return
    root, base = Path(config.rootpath).resolve(), Path(config.option.basetemp).resolve()
    if root not in base.parents or not base.is_dir():
        return
    logging.shutdown()
    gc.collect()
    for path in base.rglob("*"):
        if path.is_file() and not path.is_symlink():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    shutil.rmtree(base, ignore_errors=True)
    if base.exists():
        print(f"\ntest scratch folder could not be removed completely: {base}")
