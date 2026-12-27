"""settings.json: strict validation, and the listener notices a change to it."""
import json
import os

import pytest

from flashcards import listener, settings


def _write(tmp_path, change):
    data = json.loads(settings.SETTINGS_PATH.read_text(encoding="utf-8"))
    change(data)
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_shipped_file_is_valid():
    assert set(settings.load()) == set(settings.SCHEMA)


@pytest.mark.parametrize("change", [
    lambda d: d["coverage"].pop("batch"),
    lambda d: d["coverage"].update(extra=1),
    lambda d: d["coverage"].update(batch=0),
    lambda d: d["coverage"].update(batch="40"),
    lambda d: d["coverage"].update(batch=True),
])
def test_a_bad_file_is_refused(tmp_path, change):
    with pytest.raises(ValueError):
        settings.load(_write(tmp_path, change))


def test_the_listener_sees_a_changed_settings_file(tmp_path, monkeypatch):
    path = _write(tmp_path, lambda d: None)
    newest = listener._code_signature() + 1000
    os.utime(path, (newest, newest))
    monkeypatch.setattr(settings, "SETTINGS_PATH", path)
    assert listener._code_signature() == pytest.approx(newest)
