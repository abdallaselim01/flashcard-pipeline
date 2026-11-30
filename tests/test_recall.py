"""The recall check: a model names the taught words no card accounts for -- a smoke detector, never a gate."""
from flashcards import gateway, recall
from types import SimpleNamespace


class _Resp:
    def __init__(self, missed):
        self.parsed = recall.Recall(missed=missed)
        self.text = None


class _Client:
    """Stands in for the Gemini client: answers, or raises for its first `fail_first` calls, and counts the attempts."""
    def __init__(self, answer=None, error=None, fail_first=0):
        self.calls, self.answer, self.error, self.fail_first = [], answer, error, fail_first
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, model, contents, config):
        self.calls.append((model, contents))
        if self.error and len(self.calls) <= self.fail_first:
            raise RuntimeError(self.error)
        return _Resp(self.answer or [])


def _item(term, *compare):
    return SimpleNamespace(term=term, category="differences" if compare else "vocabulary",
                           compare=[SimpleNamespace(term=c) for c in compare])


def _run(client, items, monkeypatch, transcript="boil\nيسلق."):
    monkeypatch.setattr(recall, "make_client", lambda: client)
    monkeypatch.setattr(gateway.time, "sleep", lambda s: None)
    monkeypatch.setattr(recall, "DEADLINE_SECONDS", 5.0)        # each overloaded pass counts its 2 s pause as waited (gateway.OVERLOAD_PAUSE_SECONDS): about 3 passes, then the check is skipped
    return recall.check_recall(transcript, items, models=["m1", "m2", "m3"], log=lambda *a, **k: None)


def test_the_model_gets_the_cards_and_the_whole_transcript(monkeypatch):
    c = _Client()
    _run(c, [_item("boil"), _item("chop vs slice", "chop", "slice")], monkeypatch)
    model, contents = c.calls[0]
    assert model == "m1"
    assert "- boil (word)" in contents and "- chop vs slice (comparison)" in contents and "يسلق." in contents


def test_no_missed_word_means_every_taught_word_has_a_card(monkeypatch):
    rep = _run(_Client(answer=[]), [_item("boil")], monkeypatch)
    assert rep.missed == [] and rep.error is None
    assert "every word the instructor taught has a card" in rep.summary()


def test_a_missed_word_is_reported_with_its_reason(monkeypatch):
    ans = [recall.Missed(term="whisk", line="whisk", reason="isolated with its meaning in Vocabulary")]
    rep = _run(_Client(answer=ans), [_item("boil")], monkeypatch)
    assert rep.missed == [("whisk", "isolated with its meaning in Vocabulary")]
    assert "\u26a0" in rep.summary() and "whisk" in rep.summary()


def test_a_word_a_word_card_does_cover_is_filtered_out_mechanically(monkeypatch):
    ans = [recall.Missed(term="chop", line="chop", reason="x"), recall.Missed(term="whisk", line="whisk", reason="y")]
    rep = _run(_Client(answer=ans), [_item("chop"), _item("chop vs slice", "chop", "slice")], monkeypatch)
    assert [t for t, _ in rep.missed] == ["whisk"]


def test_a_comparison_card_does_not_account_for_a_word_he_isolated_in_vocabulary(monkeypatch):
    ans = [recall.Missed(term="chop", line="chop", reason="isolated in Vocabulary")]
    rep = _run(_Client(answer=ans), [_item("chop vs slice", "chop", "slice")], monkeypatch)
    assert [t for t, _ in rep.missed] == ["chop"]


def test_a_busy_server_is_asked_again_over_the_whole_chain_then_skipped_never_raised(monkeypatch):
    c = _Client(error="503 UNAVAILABLE", fail_first=10**6)
    rep = _run(c, [_item("boil")], monkeypatch)
    assert rep.error and "skipped" in rep.summary() and rep.missed == []
    assert len(c.calls) >= 6 and {m for m, _ in c.calls} == {"m1", "m2", "m3"}              # every model, repeatedly (it used to stop at two)


def test_a_spent_quota_is_not_asked_again(monkeypatch):
    class Api429(Exception):
        code = 429
        details = {"error": {"details": [{"retryDelay": "85229s"}]}}

    c = _Client(error="x", fail_first=10**6)
    c.models = SimpleNamespace(generate_content=lambda model, contents, config: (c.calls.append((model, contents)), (_ for _ in ()).throw(Api429("429 RESOURCE_EXHAUSTED")))[1])
    rep = _run(c, [_item("boil")], monkeypatch)
    assert rep.error and "QUOTA_EXHAUSTED" in rep.error and [m for m, _ in c.calls] == ["m1", "m2", "m3"]   # each model refused once, never again


def test_a_busy_server_that_recovers_gives_the_answer(monkeypatch):
    ans = [recall.Missed(term="whisk", line="whisk", reason="y")]
    c = _Client(answer=ans, error="503 UNAVAILABLE", fail_first=3)
    rep = _run(c, [_item("boil")], monkeypatch)
    assert rep.error is None and [t for t, _ in rep.missed] == ["whisk"] and len(c.calls) == 4


def test_an_empty_transcript_is_skipped(monkeypatch):
    rep = recall.check_recall("", [_item("boil")], models=["m1"])
    assert rep.error
