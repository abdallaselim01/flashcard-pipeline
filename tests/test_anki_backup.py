"""
Tests for anki.py's backup_collection() -- the safety net that
the bulk-edit scripts (audit_cards.py, dedupe_rule_sections.py, ...) call before
touching existing notes directly via AnkiConnect. Uses a temporary fake
%APPDATA%\\Anki2\\<profile>\\collection.anki2 rather than the real one, so
the test suite never touches the user's actual Anki data.
"""
from __future__ import annotations

import os

from flashcards import anki


def test_backup_collection_copies_file(tmp_path, monkeypatch):
    # Set up a fake %APPDATA%\Anki2\User 1\collection.anki2
    fake_appdata = tmp_path / "AppData"
    profile_dir = fake_appdata / "Anki2" / "User 1"
    profile_dir.mkdir(parents=True)
    collection_file = profile_dir / "collection.anki2"
    collection_file.write_bytes(b"fake-anki-collection-bytes")

    monkeypatch.setenv("APPDATA", str(fake_appdata))

    # tests/conftest.py points anki.BACKUPS_ROOT into this test's temp folder, so the real backups/ is never touched.
    dest_dir = anki.backup_collection(reason="pytest", log=lambda *_: None)

    assert dest_dir is not None
    assert os.path.isdir(dest_dir)

    copied_path = os.path.join(dest_dir, "User 1", "collection.anki2")
    assert os.path.isfile(copied_path)
    assert open(copied_path, "rb").read() == b"fake-anki-collection-bytes"


def test_backup_collection_returns_none_when_no_appdata(monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    result = anki.backup_collection(reason="pytest", log=lambda *_: None)
    assert result is None


def test_backup_collection_returns_none_when_no_collection_found(tmp_path, monkeypatch):
    fake_appdata = tmp_path / "AppData"
    (fake_appdata / "Anki2").mkdir(parents=True)  # exists, but no profile/collection inside
    monkeypatch.setenv("APPDATA", str(fake_appdata))

    result = anki.backup_collection(reason="pytest", log=lambda *_: None)
    assert result is None


def _make_live_collection(profile_dir, rows=3):
    """A collection held the way Anki holds its own: WAL journal, EXCLUSIVE lock, connection left open, and the rows still only in
    the -wal file (never checkpointed). No other connection can read it -- the backup has to work from the files."""
    import sqlite3
    con = sqlite3.connect(profile_dir / "collection.anki2")
    con.execute("pragma journal_mode=wal")
    con.execute("pragma wal_autocheckpoint=0")
    con.execute("pragma locking_mode=exclusive")
    con.execute("create table notes (id integer primary key, flds text)")
    con.executemany("insert into notes (flds) values (?)", [(f"n{i}",) for i in range(rows)])
    con.commit()
    return con


def test_a_backup_taken_while_anki_holds_the_collection_exclusively_is_complete_and_verified(tmp_path, monkeypatch):
    import sqlite3
    fake_appdata = tmp_path / "AppData"
    profile_dir = fake_appdata / "Anki2" / "User 1"
    profile_dir.mkdir(parents=True)
    live = _make_live_collection(profile_dir, rows=3)
    monkeypatch.setenv("APPDATA", str(fake_appdata))
    # the premise: a second connection really cannot read the live file
    blocked = sqlite3.connect(profile_dir / "collection.anki2", timeout=0.2)
    try:
        blocked.execute("select count(*) from notes").fetchone()
        premise_holds = False
    except sqlite3.OperationalError:
        premise_holds = True
    finally:
        blocked.close()
    msgs = []
    try:
        dest = anki.backup_collection(reason="pytest", log=msgs.append)
    finally:
        live.close()
    copied = os.path.join(dest, "User 1", "collection.anki2")
    assert premise_holds
    assert anki.verify_sqlite_file(copied) is None
    assert sqlite3.connect(copied).execute("select count(*) from notes").fetchone()[0] == 3   # the rows that lived only in the WAL
    assert not any("FAILED" in m for m in msgs)


def test_verify_sqlite_file_flags_a_file_that_is_not_a_database(tmp_path):
    bad = tmp_path / "collection.anki2"
    bad.write_bytes(b"this is not sqlite" * 50)
    assert anki.verify_sqlite_file(str(bad)) is not None
