"""anki._ensure_profile_loaded: Anki running on its profile screen (AnkiConnect answers `version`, nothing else) is not "running"."""
import pytest

from flashcards import anki


def _anki(monkeypatch, *, active, profiles, collection_after):
    """A fake AnkiConnect: `deckNames` fails with "collection is not available" until `loadProfile` was called `collection_after`
    times (0 = the collection is open from the start)."""
    calls = []

    def invoke(action, **params):
        calls.append(action)
        if action == "deckNames":
            if calls.count("loadProfile") >= collection_after:
                return ["Default"]
            raise anki.AnkiConnectError("collection is not available")
        if action == "getProfiles":
            return profiles
        if action == "getActiveProfile":
            return active
        if action == "loadProfile":
            return True
        raise AssertionError(action)

    monkeypatch.setattr(anki, "_invoke", invoke)
    monkeypatch.setattr(anki.time, "sleep", lambda s: None)
    return calls


def test_an_open_profile_is_left_alone(monkeypatch):
    calls = _anki(monkeypatch, active="User 1", profiles=["User 1"], collection_after=0)
    anki._ensure_profile_loaded(log=lambda *_: None)
    assert calls == ["deckNames"]


def test_the_only_profile_is_opened_when_none_is_and_the_call_then_waits_for_the_collection(monkeypatch):
    calls = _anki(monkeypatch, active=None, profiles=["User 1"], collection_after=1)
    said = []
    anki._ensure_profile_loaded(log=said.append)
    assert calls.count("loadProfile") == 1 and calls[-1] == "deckNames" and "User 1" in said[0]


def test_several_profiles_and_none_open_is_an_error_that_names_them(monkeypatch):
    _anki(monkeypatch, active=None, profiles=["A", "B"], collection_after=1)
    with pytest.raises(anki.AnkiConnectError, match="A, B"):
        anki._ensure_profile_loaded(log=lambda *_: None)


def test_a_collection_that_never_opens_is_an_error_after_the_timeout(monkeypatch):
    _anki(monkeypatch, active="User 1", profiles=["User 1"], collection_after=99)
    clock = iter(range(0, 1000))
    monkeypatch.setattr(anki.time, "time", lambda: next(clock))
    with pytest.raises(anki.AnkiConnectError, match="not open after 5s"):
        anki._ensure_profile_loaded(log=lambda *_: None, timeout=5)


def test_another_anki_error_is_not_swallowed(monkeypatch):
    def invoke(action, **params):
        raise anki.AnkiConnectError("something else")

    monkeypatch.setattr(anki, "_invoke", invoke)
    with pytest.raises(anki.AnkiConnectError, match="something else"):
        anki._ensure_profile_loaded(log=lambda *_: None)


def test_a_collection_busy_with_a_lifecycle_operation_is_waited_for(monkeypatch):
    busy = {"left": 1}

    def invoke(action, **params):
        if action == "deckNames":
            if busy["left"]:
                busy["left"] -= 1
                raise anki.AnkiConnectError("Collection lifecycle operation is active")
            return ["Default"]
        return {"getProfiles": ["User 1"], "getActiveProfile": "User 1"}[action]

    monkeypatch.setattr(anki, "_invoke", invoke)
    monkeypatch.setattr(anki.time, "sleep", lambda s: None)
    anki._ensure_profile_loaded(log=lambda *_: None)
    assert busy["left"] == 0
