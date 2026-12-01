"""anki.sync: the AnkiWeb sync keeps the collection busy while it runs; sync() waits for it so the next read does not fail on it."""
from flashcards import anki

BUSY = "Collection lifecycle operation is active"


def _fake(monkeypatch, answers):
    """`sync` is accepted; the answers of `deckNames` follow `answers` (an Exception is raised, anything else is returned)."""
    calls, answers = [], iter(answers)

    def invoke(action, **params):
        calls.append(action)
        if action == "sync":
            return None
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(anki, "_invoke", invoke)
    monkeypatch.setattr(anki.time, "sleep", lambda s: None)
    return calls


def test_sync_waits_until_the_collection_answers_again(monkeypatch):
    busy = anki.AnkiConnectError(BUSY)
    calls = _fake(monkeypatch, [busy, busy, ["Default"]])
    assert anki.sync() is True
    assert calls == ["sync", "deckNames", "deckNames", "deckNames"]


def test_sync_stops_waiting_after_the_timeout_but_the_sync_was_started(monkeypatch):
    calls = _fake(monkeypatch, [anki.AnkiConnectError(BUSY)] * 50)
    clock = iter(range(0, 1000))
    monkeypatch.setattr(anki.time, "time", lambda: next(clock))
    assert anki.sync(timeout=5) is True
    assert calls[0] == "sync" and 1 < len(calls) < 50


def test_a_sync_anki_refuses_is_false_and_nothing_is_waited_for(monkeypatch):
    calls = []

    def refuse(action, **params):
        calls.append(action)
        raise anki.AnkiConnectError("not signed in")

    monkeypatch.setattr(anki, "_invoke", refuse)
    assert anki.sync() is False and calls == ["sync"]


def test_another_error_while_waiting_is_false_not_an_exception(monkeypatch):
    _fake(monkeypatch, [anki.AnkiConnectError("connection lost")])
    assert anki.sync() is False
