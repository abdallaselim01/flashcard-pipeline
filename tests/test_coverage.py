"""Candidate enumeration (code) and closed-list coverage (the model decides every candidate)."""
from types import SimpleNamespace

import pytest

from flashcards import coverage
from flashcards.candidates import enumerate_candidates
from flashcards.extractor import VocabItem

YANI = "\u064a\u0639\u0646\u064a"
KALIMA = "\u0643\u0644\u0645\u0629"
RULES = "\u0641\u0642\u0631\u0629 \u0641\u064a \u0627\u0644\u0639\u0645\u0642"
AR = "\u0645\u0639\u0646\u0649"

TRANSCRIPT = "\n".join([
    "Packaging", "packaging", AR + " " + "\u0627\u0644\u062a\u063a\u0644\u064a\u0641.",
    f"{KALIMA} pack {YANI} {AR}\u060c \u0648 package {YANI} {AR}",
    "Cashier", "cashier", f"{YANI} {AR}.",
    *(["\u0646\u0635 \u0639\u0627\u062f\u064a"] * 10),            # the story part: far from the last entry
    "Discount \u062e\u0635\u0645.",
    "Website: \u0645\u0648\u0642\u0639 \u0625\u0644\u0643\u062a\u0631\u0648\u0646\u064a.",
    "Ali pushed his trolley\u060c \u062f\u0641\u0639 \u0639\u0644\u064a \u0639\u0631\u0628\u062a\u0647.",   # a sentence translation: not an entry
    f"{KALIMA} laugh {YANI} {AR}\u060c",
    f"arrange {YANI} {AR} \u0648 neat {YANI} {AR}",
    f"\u0628\u062a\u0645\u0631\u0631\u0647\u0627 \u0643\u062f\u0629 \u0627\u0633\u0645\u0647 swipe.",    # named, not glossed: \"called swipe\"
    f"\u0641\u0642\u0631\u0629 \"{RULES}\"",
    f"{KALIMA} frozen {YANI} {AR}",           # after the rules section opens: never a candidate
])


def test_enumeration_finds_blocks_and_inline_glosses_and_flags_the_label_and_the_entry_it_is_under():
    cs = {c.term: c for c in enumerate_candidates(TRANSCRIPT, RULES)}
    assert cs["Packaging"].kind == "block" and cs["Cashier"].kind == "block"
    assert cs["pack"].kind == "inline" and cs["pack"].labelled and cs["pack"].under == "Packaging"
    assert cs["laugh"].labelled and cs["laugh"].under == ""            # far from the last entry
    assert not cs["arrange"].labelled and not cs["neat"].labelled
    assert cs["Discount"].kind == "line" and cs["Website"].kind == "line"          # "English <meaning>" / "English: <meaning>"
    assert not any("trolley" in c.term.lower() for c in cs.values())              # English, comma, Arabic: a translation
    assert cs["swipe"].kind == "inline" and not cs["swipe"].labelled   # found through "called X"
    assert "frozen" not in cs                                           # the rules section is cut off
    assert [c.id for c in cs.values()] == [f"c{i:02d}" for i in range(1, len(cs) + 1)]


COURSE = SimpleNamespace(candidate_rules="x", announced_sections=(("rules", RULES),), system_prompt="p")


def _item(term):
    return VocabItem(term=term, meaning="m", category="vocabulary")


def _fake(monkeypatch, decisions, made=None, answered_first=None):
    calls = {"decide": [], "items": []}

    def ask_decisions(course, batch, log):
        calls["decide"].append([c.term for c in batch])
        return [d for d in decisions(batch) if answered_first is None or len(calls["decide"]) > 1 or d.id in answered_first]

    def ask_items(course, title, text, terms, log):
        calls["items"].append(list(terms))
        return [_item(t) for t in terms] if made is None else made

    monkeypatch.setattr(coverage, "_ask_decisions", ask_decisions)
    monkeypatch.setattr(coverage, "_ask_items", ask_items)
    return calls


def test_a_plain_gloss_the_model_rejects_is_dropped_a_decided_card_without_an_item_is_created(monkeypatch):
    def decisions(batch):
        return [coverage.Decision(id=c.id, card=c.term not in ("arrange", "neat", "pack"), reason="r") for c in batch]
    calls = _fake(monkeypatch, decisions)
    logs = []
    out = coverage.apply_coverage(COURSE, "t", TRANSCRIPT, [_item("arrange"), _item("neat"), _item("Packaging")], logs.append)
    terms = sorted(i.term for i in out)
    assert "arrange" not in terms and "neat" not in terms            # rejected glosses are gone
    assert "Packaging" in terms and "Cashier" in terms and "laugh" in terms   # Cashier, laugh: decided card, created
    assert calls["items"] == [["Cashier", "Discount", "Website", "laugh", "swipe"]]                   # only what no item covered, once each
    assert any("skipped" in line and "arrange" in line for line in logs)


def test_a_candidate_left_unanswered_is_asked_again_and_only_that_one(monkeypatch):
    first = {"c01"}
    calls = _fake(monkeypatch, lambda batch: [coverage.Decision(id=c.id, card=True) for c in batch], answered_first=first)
    coverage.apply_coverage(COURSE, "t", TRANSCRIPT, [], lambda *_: None)
    assert len(calls["decide"]) == 2 and len(calls["decide"][1]) == len(calls["decide"][0]) - 1


def test_the_run_stops_when_a_candidate_never_gets_a_decision(monkeypatch):
    monkeypatch.setattr(coverage, "_ask_decisions", lambda course, batch, log: [])
    with pytest.raises(RuntimeError):
        coverage.apply_coverage(COURSE, "t", TRANSCRIPT, [], lambda *_: None)


def test_a_course_without_candidate_rules_is_left_alone():
    items = [_item("x")]
    assert coverage.apply_coverage(SimpleNamespace(candidate_rules=""), "t", TRANSCRIPT, items) is items
