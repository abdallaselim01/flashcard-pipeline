"""scripts/audit_cards.py never renames a card to a term another card already has."""
import importlib.util
import sys
from pathlib import Path

import pytest

from flashcards.cardedit import render
from flashcards.extractor import VocabItem


@pytest.fixture(scope="module")
def audit():
    path = Path(__file__).resolve().parent.parent / "scripts" / "audit_cards.py"
    spec = importlib.util.spec_from_file_location("audit_cards_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod   # pydantic resolves the script's forward references through sys.modules
    spec.loader.exec_module(mod)
    return mod


def _card(term, note_id=1):
    back = render(VocabItem(term=term, meaning="بكى", category="vocabulary", example=f"She {term}."), "", [])
    return {"id": note_id, "term": term, "category": "vocabulary", "back": back, "roundtrip": True}


def test_a_term_is_not_renamed_to_one_another_card_already_has(audit):
    ch, rej = audit.propose(_card("cried with joy"), audit.AuditCard(idx=0, term="cry with joy"), "", {"cried with joy", "cry with joy"})
    assert ch is None and "another card already has that term" in rej[0]


def test_a_free_term_and_a_case_only_change_are_allowed(audit):
    ch, _ = audit.propose(_card("cried with joy"), audit.AuditCard(idx=0, term="cry with joy"), "", {"cried with joy"})
    assert ch == {"term": "cry with joy"}
    ch, _ = audit.propose(_card("Cry with joy"), audit.AuditCard(idx=0, term="cry with joy"), "", {"cry with joy"})
    assert ch == {"term": "cry with joy"}


def test_two_cards_of_one_run_cannot_both_be_renamed_to_the_same_term(audit, monkeypatch):
    cards = [_card("cried with joy", 1), _card("cries with joy", 2)]
    answer = audit.AuditResult(cards=[audit.AuditCard(idx=0, term="cry with joy"), audit.AuditCard(idx=1, term="cry with joy")])
    monkeypatch.setattr(audit, "ask_model", lambda *a: answer)
    changes = audit.audit_lesson(None, None, "vid", cards, "", {"cried with joy", "cries with joy"})
    assert [c["id"] for c in changes] == [1]