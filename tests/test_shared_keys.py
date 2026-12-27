import os

from flashcards import config, models


def test_shared_keys_replace_own_keys_in_reverse(tmp_path, monkeypatch):
    shared = tmp_path / "shared.env"
    shared.write_text("GEMINI_API_KEY=a\nGEMINI_API_KEY_3=b\nGEMINI_API_KEY_4=c\nOTHER=x\n", encoding="utf-8")
    monkeypatch.setattr(os, "environ", {"GEMINI_KEYS_FILE": str(shared), "GEMINI_API_KEY_FALLBACK": "old"})
    config.load_shared_keys()
    assert models._keys() == ["c", "b", "a"]
